"""Integration test: run only against a disposable opd_visit_test database."""
import os
import sys
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.engine import make_url
from app.config import settings
from app.database import get_session
from app.models.caller import Caller
from app.models.patient import Patient
from app.models.patient_booking import PatientBooking
from app.services.shared import caller_decisions, opd_visits, patient_admin, patient_categories


@unittest.skipUnless(os.environ.get("OPD_VISIT_TEST_DB") == "1"
                     and make_url(settings.sqlalchemy_url).database == "opd_visit_test",
                     "requires explicitly selected disposable opd_visit_test database")
class OpdVisitDatabaseTests(unittest.TestCase):
    def test_concurrent_new_visit_requests_create_only_one_active_visit(self):
        phone = "+91" + str(int(uuid.uuid4().hex[:10], 16) % 10**10).zfill(10)
        with get_session() as db:
            patient = Patient(full_name="Concurrent Test", phone_number=phone, care_stage="opd")
            db.add(patient)
            db.flush()
            patient_id = patient.id
        def start():
            try:
                opd_visits.change_visit(patient_id, "start", "Staff")
                return "started"
            except opd_visits.VisitError:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda _: start(), range(2)))
        self.assertCountEqual(outcomes, ["started", "conflict"])

    def test_approval_complete_and_return_preserve_booking_and_categories(self):
        phone = "+91" + str(int(uuid.uuid4().hex[:10], 16) % 10**10).zfill(10)
        with get_session() as db:
            caller = Caller(phone=phone, name="Visit Test", age=35)
            db.add(caller)
            db.flush()
            caller_id = caller.id
        patient_id = caller_decisions.approve_caller(caller_id, updated_by="Staff")["patient_id"]
        category = patient_categories.create_category("Visit test " + uuid.uuid4().hex[:10])
        patient_categories.add_patients(category["id"], [patient_id])
        with get_session() as db:
            booking = PatientBooking(patient_id=patient_id, stage="opd",
                                     appointment_at=datetime.now(timezone.utc) + timedelta(days=3),
                                     status="confirmed")
            db.add(booking)
            db.flush()
            booking_id = booking.id
        self.assertEqual(patient_admin.get_profile(patient_id)["opd_visit_status"], "active")
        opd_visits.change_visit(patient_id, "complete", "Staff")
        profile = patient_admin.get_profile(patient_id)
        self.assertEqual(profile["opd_visit_status"], "completed")
        self.assertEqual(next(p for p in patient_admin.list_patients(None, 500) if p["id"] == patient_id)["opd_visit_status"], "completed")
        self.assertEqual(patient_categories.list_patient_categories(patient_id)[0]["id"], category["id"])
        with get_session() as db:
            self.assertEqual(db.get(Patient, patient_id).care_stage, "opd")
            self.assertEqual(db.get(PatientBooking, booking_id).status, "confirmed")
        opd_visits.change_visit(patient_id, "start", "Staff")
        profile = patient_admin.get_profile(patient_id)
        self.assertEqual(profile["opd_visit_status"], "active")
        self.assertEqual([v["status"] for v in profile["opd_visits"]], ["active", "completed"])


if __name__ == "__main__":
    unittest.main()
