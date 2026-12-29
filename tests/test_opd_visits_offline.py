"""OPD visit tracking against an isolated in-memory database."""
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models.patient import Patient
from app.models.care_episode import CareEpisode
from app.models.opd_visit import OpdVisit
from app.routes.v1 import staff
from app.routes.v1.appointments import _require_key
from app.services.shared import opd_visits


class OpdVisitsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        for table in (Patient.__table__, CareEpisode.__table__, OpdVisit.__table__):
            table.create(self.engine, checkfirst=True)
        with Session(self.engine) as db:
            db.add(Patient(id=1, full_name="Test Patient", phone_number="+919900001234", care_stage="opd"))
            db.commit()

        @contextmanager
        def session():
            with Session(self.engine, expire_on_commit=False) as db:
                try:
                    yield db
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
        self.session = session
        self.patcher = patch.object(opd_visits, "get_session", session)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.engine.dispose)

    def test_complete_legacy_and_start_new_preserves_history(self):
        completed = opd_visits.change_visit(1, "complete", "Staff")
        self.assertEqual(completed["status"], "completed")
        self.assertIsNone(completed["started_at"])
        self.assertEqual(completed["completed_by"], "Staff")
        with self.assertRaises(opd_visits.VisitError):
            opd_visits.change_visit(1, "complete", "Staff")
        active = opd_visits.change_visit(1, "start", "Staff")
        self.assertEqual(active["status"], "active")
        self.assertNotEqual(active["id"], completed["id"])
        with self.assertRaises(opd_visits.VisitError):
            opd_visits.change_visit(1, "start", "Staff")
        with self.session() as db:
            self.assertEqual(db.get(Patient, 1).care_stage, "opd")
            self.assertEqual(len(list(db.scalars(select(OpdVisit)))), 2)

    def test_stage_changes_are_not_visit_actions(self):
        with self.session() as db:
            db.add(CareEpisode(patient_id=1, stage="pre_op", status="active"))
        with self.assertRaises(opd_visits.VisitError) as error:
            opd_visits.change_visit(1, "complete", "Staff")
        self.assertEqual(error.exception.status, 409)

    def test_api_completion_and_new_visit(self):
        app = FastAPI()
        app.include_router(staff.router)
        app.dependency_overrides[_require_key] = lambda: None
        with TestClient(app) as client:
            complete = client.post("/staff/patients/1/opd-visit/complete", json={"updated_by": "Staff"})
            self.assertEqual(complete.status_code, 200)
            self.assertEqual(complete.json()["status"], "completed")
            self.assertEqual(client.post("/staff/patients/1/opd-visit/complete", json={}).status_code, 409)
            self.assertEqual(client.post("/staff/patients/1/opd-visit/start", json={}).json()["status"], "active")
            self.assertEqual(client.post("/staff/patients/999/opd-visit/start", json={}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
