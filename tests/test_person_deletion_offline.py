"""Permanent deletion tests use an isolated SQLite database, never the configured database."""
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import Patient, Caller, CallLog, CallMessage, CallSummary
from app.routes.v1 import staff
from app.routes.v1.appointments import settings
from app.services.shared import person_deletion


class PersonDeletionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        @event.listens_for(self.engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
        Base.metadata.create_all(self.engine)
        @contextmanager
        def session():
            with Session(self.engine) as db:
                try:
                    yield db
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
        self.session = session
        self.patcher = patch.object(person_deletion, "get_session", session)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.engine.dispose)
        with session() as db:
            db.add_all([Patient(id=1, full_name="One", phone_number="+111"),
                        Patient(id=2, full_name="Two", phone_number="+222")])
            db.flush()
            db.add_all([Caller(id=1, patient_id=1, phone="+111", status="approved"),
                        Caller(id=2, phone="+333", status="open")])
            db.flush()
            db.add_all([CallLog(call_id="call-1", caller_phone="+111", caller_id=1, patient_id=1, ended_at=datetime.now(timezone.utc)),
                        CallMessage(call_id="call-1", caller_id=1, phone="+111", seq=1, role="patient", text="hello"),
                        CallSummary(call_id="call-1", summary="test", urgency="routine")])

    def test_delete_patient_and_history_without_touching_others(self):
        self.assertTrue(person_deletion.delete_person("patient", 1))
        with self.session() as db:
            self.assertIsNone(db.get(Patient, 1))
            self.assertIsNotNone(db.get(Patient, 2))
            self.assertIsNotNone(db.get(Caller, 2))
            self.assertEqual(list(db.scalars(select(CallMessage))), [])
            self.assertEqual(list(db.scalars(select(CallSummary))), [])

    def test_unapproved_caller_and_missing_person(self):
        self.assertTrue(person_deletion.delete_person("caller", 2))
        self.assertFalse(person_deletion.delete_person("caller", 2))
        with self.assertRaises(person_deletion.DeletionConflict):
            person_deletion.delete_person("caller", 1)

    def test_active_call_rolls_back(self):
        with self.session() as db:
            db.scalar(select(CallLog).where(CallLog.call_id == "call-1")).ended_at = None
        with self.assertRaises(person_deletion.DeletionConflict):
            person_deletion.delete_person("patient", 1)
        with self.session() as db:
            self.assertIsNotNone(db.get(Patient, 1))
            self.assertIsNotNone(db.get(Caller, 1))
            self.assertIsNotNone(db.scalar(select(CallMessage)))

    def test_database_failure_rolls_back_partial_deletion(self):
        def fail_on_patient_delete(conn, cursor, statement, parameters, context, executemany):
            if statement.lower().startswith("delete from patients"):
                raise RuntimeError("simulated database failure")
        event.listen(self.engine, "before_cursor_execute", fail_on_patient_delete)
        try:
            with self.assertRaises(RuntimeError):
                person_deletion.delete_person("patient", 1)
        finally:
            event.remove(self.engine, "before_cursor_execute", fail_on_patient_delete)
        with self.session() as db:
            self.assertIsNotNone(db.get(Patient, 1))
            self.assertIsNotNone(db.get(Caller, 1))
            self.assertIsNotNone(db.scalar(select(CallMessage)))

    def test_api_requires_existing_dashboard_key(self):
        app = FastAPI()
        app.include_router(staff.router)
        with patch.object(settings, "ADMIN_API_KEY", "test-key"), patch.object(person_deletion, "delete_person", return_value=True) as delete_person:
            client = TestClient(app)
            self.assertEqual(client.delete("/staff/person-management/patient/1").status_code, 401)
            delete_person.assert_not_called()
            self.assertEqual(client.delete("/staff/person-management/patient/1", headers={"X-API-Key": "test-key"}).status_code, 200)

    def test_reconcile_endpoint_requires_key_and_does_not_delete(self):
        app = FastAPI()
        app.include_router(staff.router)
        result = {"verified": 2, "unresolved": 0, "updated": 2}
        with patch.object(settings, "ADMIN_API_KEY", "test-key"), \
             patch.object(person_deletion, "reconcile_patient_call_ends", return_value=result) as reconcile, \
             patch.object(person_deletion, "delete_person") as delete_person:
            client = TestClient(app)
            denied = client.post("/staff/person-management/patient/1/reconcile-calls")
            self.assertEqual(denied.status_code, 401)
            reconcile.assert_not_called()
            response = client.post("/staff/person-management/patient/1/reconcile-calls",
                                   headers={"X-API-Key": "test-key"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), result)
            reconcile.assert_called_once_with(1)
            delete_person.assert_not_called()
            client.close()

    def test_reconcile_endpoint_reports_provider_failure_without_deletion(self):
        app = FastAPI()
        app.include_router(staff.router)
        with patch.object(settings, "ADMIN_API_KEY", "test-key"), \
             patch.object(person_deletion, "reconcile_patient_call_ends", side_effect=RuntimeError("provider down")), \
             patch.object(person_deletion, "delete_person") as delete_person:
            client = TestClient(app)
            response = client.post("/staff/person-management/patient/1/reconcile-calls",
                                   headers={"X-API-Key": "test-key"})
            self.assertEqual(response.status_code, 503)
            delete_person.assert_not_called()
            client.close()

    def test_reconciliation_uses_provider_confirmed_apply_only(self):
        client = MagicMock()
        adapter = MagicMock()
        adapter._rest.return_value.__enter__.return_value = client
        result = {"verified": 1, "unresolved": 1, "updated": 1}
        with patch.object(settings, "TELEPHONY_PROVIDER", "plivo"), \
             patch("app.telephony.plivo.plivo_adapter.PlivoAdapter", return_value=adapter), \
             patch("app.scripts.reconcile_patient_calls.reconcile_patient_calls", return_value=result) as reconcile:
            self.assertEqual(person_deletion.reconcile_patient_call_ends(1), result)
        reconcile.assert_called_once_with(1, client, apply=True)

    def test_reconciliation_rejects_other_providers(self):
        with patch.object(settings, "TELEPHONY_PROVIDER", "twilio"), \
             patch("app.scripts.reconcile_patient_calls.reconcile_patient_calls") as reconcile:
            with self.assertRaises(RuntimeError):
                person_deletion.reconcile_patient_call_ends(1)
        reconcile.assert_not_called()

    def test_confirmed_ended_call_can_be_rechecked_then_deleted(self):
        with self.session() as db:
            db.scalar(select(CallLog).where(CallLog.call_id == "call-1")).ended_at = None
        client = MagicMock()
        client.calls.get.return_value = SimpleNamespace(
            call_uuid="call-1", end_time=(datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        )
        adapter = MagicMock()
        adapter._rest.return_value.__enter__.return_value = client
        with patch.object(settings, "TELEPHONY_PROVIDER", "plivo"), \
             patch("app.telephony.plivo.plivo_adapter.PlivoAdapter", return_value=adapter), \
             patch("app.scripts.reconcile_patient_calls.get_session", self.session):
            result = person_deletion.reconcile_patient_call_ends(1)
        self.assertEqual(result, {"verified": 1, "unresolved": 0, "updated": 1})
        with self.session() as db:
            self.assertIsNotNone(db.get(Patient, 1))  # recheck itself never deletes
        self.assertTrue(person_deletion.delete_person("patient", 1))

    def test_unconfirmed_provider_call_stays_blocked(self):
        with self.session() as db:
            db.scalar(select(CallLog).where(CallLog.call_id == "call-1")).ended_at = None
        client = MagicMock()
        client.calls.get.return_value = SimpleNamespace(call_uuid="call-1", end_time=None)
        adapter = MagicMock()
        adapter._rest.return_value.__enter__.return_value = client
        with patch.object(settings, "TELEPHONY_PROVIDER", "plivo"), \
             patch("app.telephony.plivo.plivo_adapter.PlivoAdapter", return_value=adapter), \
             patch("app.scripts.reconcile_patient_calls.get_session", self.session):
            result = person_deletion.reconcile_patient_call_ends(1)
        self.assertEqual(result, {"verified": 0, "unresolved": 1, "updated": 0})
        with self.assertRaises(person_deletion.DeletionConflict):
            person_deletion.delete_person("patient", 1)

    def test_delete_endpoint_automatically_rechecks_confirmed_ended_call(self):
        with self.session() as db:
            db.scalar(select(CallLog).where(CallLog.call_id == "call-1")).ended_at = None
        client = MagicMock()
        client.calls.get.return_value = SimpleNamespace(
            call_uuid="call-1", end_time=(datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        )
        adapter = MagicMock()
        adapter._rest.return_value.__enter__.return_value = client
        app = FastAPI()
        app.include_router(staff.router)
        with patch.object(settings, "TELEPHONY_PROVIDER", "plivo"), \
             patch.object(settings, "ADMIN_API_KEY", "test-key"), \
             patch("app.telephony.plivo.plivo_adapter.PlivoAdapter", return_value=adapter), \
             patch("app.scripts.reconcile_patient_calls.get_session", self.session):
            with TestClient(app) as api:
                response = api.delete("/staff/person-management/patient/1",
                                      headers={"X-API-Key": "test-key"})
        self.assertEqual(response.status_code, 200)
        with self.session() as db:
            self.assertIsNone(db.get(Patient, 1))
            self.assertIsNotNone(db.get(Patient, 2))

    def test_delete_endpoint_keeps_unconfirmed_call_and_patient(self):
        with self.session() as db:
            db.scalar(select(CallLog).where(CallLog.call_id == "call-1")).ended_at = None
        client = MagicMock()
        client.calls.get.return_value = SimpleNamespace(call_uuid="call-1", end_time=None)
        adapter = MagicMock()
        adapter._rest.return_value.__enter__.return_value = client
        app = FastAPI()
        app.include_router(staff.router)
        with patch.object(settings, "TELEPHONY_PROVIDER", "plivo"), \
             patch.object(settings, "ADMIN_API_KEY", "test-key"), \
             patch("app.telephony.plivo.plivo_adapter.PlivoAdapter", return_value=adapter), \
             patch("app.scripts.reconcile_patient_calls.get_session", self.session):
            with TestClient(app) as api:
                response = api.delete("/staff/person-management/patient/1",
                                      headers={"X-API-Key": "test-key"})
        self.assertEqual(response.status_code, 409)
        with self.session() as db:
            self.assertIsNotNone(db.get(Patient, 1))
            self.assertIsNone(db.scalar(select(CallLog).where(CallLog.call_id == "call-1")).ended_at)

    def test_recheck_failure_and_new_call_never_bypass_deletion_guard(self):
        conflict = person_deletion.UnfinishedCallConflict("unconfirmed")
        with patch.object(person_deletion, "delete_person", side_effect=conflict) as delete, \
             patch.object(person_deletion, "reconcile_patient_call_ends", side_effect=RuntimeError("unavailable")):
            with self.assertRaises(person_deletion.UnfinishedCallConflict):
                person_deletion.delete_person_with_call_recheck("patient", 1)
            delete.assert_called_once()
        with patch.object(person_deletion, "delete_person", side_effect=[conflict, conflict]) as delete, \
             patch.object(person_deletion, "reconcile_patient_call_ends",
                          return_value={"verified": 1, "unresolved": 0, "updated": 1}):
            with self.assertRaises(person_deletion.UnfinishedCallConflict):
                person_deletion.delete_person_with_call_recheck("patient", 1)
            self.assertEqual(delete.call_count, 2)

    def test_conflicting_call_owner_is_rejected_before_reconciliation(self):
        with self.session() as db:
            db.add(CallLog(call_id="other-patient", caller_phone="+111", caller_id=1,
                           patient_id=2, ended_at=None))
        with patch.object(person_deletion, "reconcile_patient_call_ends") as reconcile:
            with self.assertRaisesRegex(person_deletion.DeletionConflict, "another person"):
                person_deletion.delete_person_with_call_recheck("patient", 1)
            reconcile.assert_not_called()
        with self.session() as db:
            self.assertIsNotNone(db.get(Patient, 1))
            self.assertIsNotNone(db.get(Patient, 2))


if __name__ == "__main__":
    unittest.main()
