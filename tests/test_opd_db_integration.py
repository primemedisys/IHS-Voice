"""
Integration checks that need the TEST database (Docker Postgres). Never run this against production.
Run: python tests/test_opd_db_integration.py
It creates throw-away phone numbers and removes everything it created.
"""

import io
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openpyxl import Workbook  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.database import get_session  # noqa: E402
from app.models.appointment import Appointment  # noqa: E402
from app.models.patient import Patient  # noqa: E402
from app.services.outbound import appointments as appointment_service  # noqa: E402
from app.services.shared import patients as patient_service  # noqa: E402

KNOWN_PHONE = "+919999900071"      # has a confirmed patient
UNKNOWN_PHONE = "+919999900072"    # nobody has this number
DOB_PHONE = "+919999900073"        # row gives only a date of birth
AGE_PHONE = "+919999900074"        # row gives only an age
PHONES = [KNOWN_PHONE, UNKNOWN_PHONE, DOB_PHONE, AGE_PHONE]

_HEADER = ["Name", "Phone", "Age", "Date", "Time", "Call Date", "Call Time", "Reminder Message"]
_HEADER_WITH_DOB = ["Name", "Phone", "Age", "Date of Birth", "Date", "Time", "Call Date", "Call Time", "Reminder Message"]


def _cleanup():
    with get_session() as db:
        db.execute(delete(Appointment).where(Appointment.phone.in_(PHONES)))
        db.execute(delete(Patient).where(Patient.phone_number.in_(PHONES)))


def _sheet(rows: list[list], header: list[str] | None = None) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(header or _HEADER)
    for row in rows:
        ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _future(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def test_excel_import_creates_or_links_patients_and_gets_brief_expected_age():
    _cleanup()
    try:
        with get_session() as db:
            db.add(Patient(full_name="Known Patient", phone_number=KNOWN_PHONE,
                           date_of_birth=date(1990, 1, 1), preferred_language="hi"))

        result = appointment_service.import_excel(_sheet([
            ["Known Patient", KNOWN_PHONE, 35, _future(10), "11:00", _future(9), "10:30", "Bring X-ray reports"],
            ["Stranger", UNKNOWN_PHONE, 42, _future(10), "12:00", _future(9), "10:30", "Bring X-ray reports"],
        ]))
        assert result["imported"] == 2 and result["linked"] == 2, result
        assert result["created_patients"] == 1 and result["needs_linking"] == 0, result

        with get_session() as db:
            known = db.scalar(select(Appointment).where(Appointment.phone == KNOWN_PHONE))
            stranger = db.scalar(select(Appointment).where(Appointment.phone == UNKNOWN_PHONE))
            known_patient = db.scalar(select(Patient).where(Patient.phone_number == KNOWN_PHONE))
            stranger_patient = db.scalar(select(Patient).where(Patient.phone_number == UNKNOWN_PHONE))
            assert known.patient_id == known_patient.id and stranger.patient_id == stranger_patient.id
            known_id, stranger_id = known.id, stranger.id
            # The DOB is authoritative for an existing patient; the row's age must not overwrite it.
            expected_known = patient_service.age_from_dob(known_patient.date_of_birth)
            assert patient_service.effective_age(known_patient) == expected_known
            # A new patient from the sheet keeps the stated age with its recorded date.
            assert stranger_patient.age == 42 and stranger_patient.date_of_birth is None
            assert stranger_patient.age_recorded_on is not None

        # the appointment has no language: the call uses the patient's preferred language
        known_brief = appointment_service.get_brief(known_id)
        assert known_brief["language"] == "hi"
        assert known_brief["expected_age"] == expected_known
        stranger_brief = appointment_service.get_brief(stranger_id)
        assert stranger_brief["language"] is None
        assert stranger_brief["expected_age"] == 42

        # an explicit language on the appointment wins
        with get_session() as db:
            db.get(Appointment, known_id).language = "en"
        assert appointment_service.get_brief(known_id)["language"] == "en"

        # importing the same sheet again creates nothing new
        again = appointment_service.import_excel(_sheet([
            ["Known Patient", KNOWN_PHONE, 35, _future(10), "11:00", _future(9), "10:30", "Bring X-ray reports"],
        ]))
        assert again["imported"] == 0 and again["skipped"][0]["reason"] == (
            "This phone number already has a reminder at this appointment time.")
    finally:
        _cleanup()


def test_excel_import_accepts_age_or_dob_and_skips_rows_missing_both():
    _cleanup()
    try:
        dob = date(2004, 12, 5)
        result = appointment_service.import_excel(_sheet([
            ["Dob Only", DOB_PHONE, None, "05/12/2004", _future(10), "11:00", _future(9), "10:30", "Bring X-ray reports"],
            ["Age Only", AGE_PHONE, 22, None, _future(10), "12:00", _future(9), "10:30", "Bring X-ray reports"],
            ["No Age", UNKNOWN_PHONE, None, None, _future(10), "13:00", _future(9), "10:30", "Bring X-ray reports"],
            ["Bad Age", KNOWN_PHONE, "abc", None, _future(10), "14:00", _future(9), "10:30", "Bring X-ray reports"],
        ], _HEADER_WITH_DOB))
        assert result["imported"] == 2, result
        assert result["skipped"] == [
            {"row": 4, "reason": "missing age or date of birth"},
            {"row": 5, "reason": "invalid age"},
        ], result["skipped"]

        with get_session() as db:
            dob_patient = db.scalar(select(Patient).where(Patient.phone_number == DOB_PHONE))
            age_patient = db.scalar(select(Patient).where(Patient.phone_number == AGE_PHONE))
            assert dob_patient.date_of_birth == dob
            # DOB is authoritative: the age is derived from it and stored with its recorded date.
            assert dob_patient.age == patient_service.age_from_dob(dob)
            assert dob_patient.age_recorded_on is not None
            assert age_patient.age == 22 and age_patient.date_of_birth is None
            dob_appt = db.scalar(select(Appointment).where(Appointment.phone == DOB_PHONE))
            age_appt = db.scalar(select(Appointment).where(Appointment.phone == AGE_PHONE))
            assert appointment_service.get_brief(dob_appt.id)["expected_age"] == patient_service.age_from_dob(dob)
            assert appointment_service.get_brief(age_appt.id)["expected_age"] == 22
            # the skipped rows created no patient or appointment
            assert db.scalar(select(Patient.id).where(Patient.phone_number == UNKNOWN_PHONE)) is None
            assert db.scalar(select(Appointment.id).where(Appointment.phone == KNOWN_PHONE)) is None
    finally:
        _cleanup()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
