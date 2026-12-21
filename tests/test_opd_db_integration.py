"""
Integration checks that need the TEST database (Docker Postgres). Never run this against production.
Run: python tests/test_opd_db_integration.py
It creates two throw-away phone numbers and removes everything it created.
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

KNOWN_PHONE = "+919999900071"      # has a confirmed patient
UNKNOWN_PHONE = "+919999900072"    # nobody has this number


def _cleanup():
    with get_session() as db:
        db.execute(delete(Appointment).where(Appointment.phone.in_([KNOWN_PHONE, UNKNOWN_PHONE])))
        db.execute(delete(Patient).where(Patient.phone_number == KNOWN_PHONE))


def _sheet(rows: list[list]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["Name", "Phone", "Date", "Time", "Call Date", "Call Time", "Reminder Message"])
    for row in rows:
        ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _future(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def test_excel_import_links_by_phone_and_language_falls_back_to_the_patient():
    _cleanup()
    try:
        with get_session() as db:
            db.add(Patient(full_name="Known Patient", phone_number=KNOWN_PHONE,
                           date_of_birth=date(1990, 1, 1), preferred_language="hi"))

        result = appointment_service.import_excel(_sheet([
            ["Known Patient", KNOWN_PHONE, _future(10), "11:00", _future(9), "10:30", "Bring X-ray reports"],
            ["Stranger", UNKNOWN_PHONE, _future(10), "12:00", _future(9), "10:30", "Bring X-ray reports"],
        ]))
        assert result["imported"] == 2 and result["linked"] == 1 and result["needs_linking"] == 1, result

        with get_session() as db:
            known = db.scalar(select(Appointment).where(Appointment.phone == KNOWN_PHONE))
            stranger = db.scalar(select(Appointment).where(Appointment.phone == UNKNOWN_PHONE))
            patient_id = db.scalar(select(Patient.id).where(Patient.phone_number == KNOWN_PHONE))
            assert known.patient_id == patient_id and stranger.patient_id is None
            known_id, stranger_id = known.id, stranger.id

        # the appointment has no language: the call uses the patient's preferred language
        assert appointment_service.get_brief(known_id)["language"] == "hi"
        assert appointment_service.get_brief(stranger_id)["language"] is None

        # an explicit language on the appointment wins
        with get_session() as db:
            db.get(Appointment, known_id).language = "en"
        assert appointment_service.get_brief(known_id)["language"] == "en"

        # importing the same sheet again creates nothing new
        again = appointment_service.import_excel(_sheet([
            ["Known Patient", KNOWN_PHONE, _future(10), "11:00", _future(9), "10:30", "Bring X-ray reports"],
        ]))
        assert again["imported"] == 0 and again["skipped"][0]["reason"] == "already imported"
    finally:
        _cleanup()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
