"""Category workflows against an isolated SQLite database."""
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.patient import Patient
from app.models.care_episode import CareEpisode
from app.models.patient_category import PatientCategory, PatientCategoryLink
from app.routes.v1 import staff
from app.routes.v1.appointments import _require_key
from app.services.shared import patient_categories as service


class PatientCategoriesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
        for table in (Patient.__table__, CareEpisode.__table__, PatientCategory.__table__, PatientCategoryLink.__table__):
            table.create(self.engine, checkfirst=True)
        with Session(self.engine) as db:
            db.add_all([Patient(id=1, full_name="Patient One", phone_number="+919900000001", care_stage="opd"),
                        Patient(id=2, full_name="Patient Two", phone_number="+919900000002", care_stage="opd")])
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
        self.patcher = patch.object(service, "get_session", session)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.engine.dispose)

    def test_create_duplicate_and_multiple_patient_memberships(self):
        category = service.create_category("  Routine  ")
        self.assertEqual(category["name"], "Routine")
        with self.assertRaises(service.CategoryError) as error:
            service.create_category("routine")
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(service.add_patients(category["id"], [1, 2])["added"], 2)
        self.assertEqual(service.add_patients(category["id"], [1])["already_present"], 1)
        self.assertEqual(service.list_categories()[0]["patient_count"], 2)
        self.assertEqual([p["id"] for p in service.list_category_patients(category["id"])], [1, 2])
        self.assertEqual(service.list_patient_categories(1)[0]["name"], "Routine")

    def test_stage_changes_do_not_change_membership(self):
        category = service.create_category("Follow up")
        service.add_patients(category["id"], [1])
        with self.session() as db:
            db.add(CareEpisode(patient_id=1, stage="pre_op", status="active"))
        self.assertEqual(service.list_category_patients(category["id"])[0]["stage"], "pre_op")
        with self.session() as db:
            episode = db.scalar(select(CareEpisode).where(CareEpisode.patient_id == 1))
            episode.stage = "post_op"
        self.assertEqual(service.list_category_patients(category["id"])[0]["stage"], "post_op")
        self.assertEqual(service.list_patient_categories(1)[0]["id"], category["id"])

    def test_delete_category_keeps_patients_and_remove_keeps_category(self):
        category = service.create_category("Group")
        service.add_patients(category["id"], [1, 2])
        self.assertTrue(service.remove_patient(category["id"], 1))
        self.assertFalse(service.remove_patient(category["id"], 1))
        self.assertEqual(service.list_categories()[0]["patient_count"], 1)
        self.assertTrue(service.delete_category(category["id"]))
        with self.session() as db:
            self.assertIsNotNone(db.get(Patient, 1))
            self.assertIsNotNone(db.get(Patient, 2))
            self.assertEqual(len(list(db.scalars(select(PatientCategoryLink)))), 0)

    def test_rejects_missing_patient_without_partial_assignment(self):
        category = service.create_category("Group")
        with self.assertRaises(service.CategoryError):
            service.add_patients(category["id"], [1, 999])
        self.assertEqual(service.list_category_patients(category["id"]), [])

    def test_staff_api_endpoints(self):
        app = FastAPI()
        app.include_router(staff.router)
        app.dependency_overrides[_require_key] = lambda: None
        with TestClient(app) as client:
            created = client.post("/staff/patient-categories", json={"name": "Routine"})
            self.assertEqual(created.status_code, 201)
            category_id = created.json()["id"]
            self.assertEqual(client.post(f"/staff/patient-categories/{category_id}/patients",
                                         json={"patient_ids": [1, 2]}).json()["added"], 2)
            self.assertEqual(client.get("/staff/patients/1/categories").json()[0]["name"], "Routine")
            self.assertEqual(len(client.get(f"/staff/patient-categories/{category_id}/patients").json()), 2)
            self.assertEqual(client.delete(f"/staff/patient-categories/{category_id}/patients/1").status_code, 200)
            self.assertEqual(client.delete(f"/staff/patient-categories/{category_id}").status_code, 200)
            self.assertEqual(client.get("/staff/patients/2/categories").json(), [])

    def test_staff_api_requires_the_shared_key(self):
        from app.config import settings
        app = FastAPI()
        app.include_router(staff.router)
        with patch.object(settings, "ADMIN_API_KEY", "category-test-key"), TestClient(app) as client:
            self.assertEqual(client.get("/staff/patient-categories").status_code, 401)
            self.assertEqual(client.post("/staff/patient-categories", json={"name": "Routine"}).status_code, 401)
            response = client.get("/staff/patient-categories", headers={"X-API-Key": "category-test-key"})
            self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
