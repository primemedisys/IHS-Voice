"""Tests for manually entered inbound-call notes, using an isolated database."""
import importlib
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models.call_logs import CallLog
from app.routes.v1.inbound import calls
from app.routes.v1.appointments import settings


class AssistantNotesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        CallLog.__table__.create(self.engine)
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
        self.patcher = patch.object(calls, "get_session", session)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.engine.dispose)
        with session() as db:
            db.add_all([CallLog(call_id="in-1", caller_phone="+111", direction="inbound"),
                        CallLog(call_id="out-1", caller_phone="+111", direction="outbound")])
        app = FastAPI()
        app.include_router(calls.router)
        self.client = TestClient(app)

    def test_save_edit_conflict_and_outbound_rejection(self):
        with patch.object(settings, "ADMIN_API_KEY", "test"):
            headers = {"X-API-Key": "test"}
            payload = {"notes": "- Knee pain\n- Follow up", "previous_notes": None}
            self.assertEqual(self.client.put("/inbound/calls/in-1/assistant-notes", json=payload).status_code, 401)
            response = self.client.put("/inbound/calls/in-1/assistant-notes", json=payload, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["assistant_notes"], payload["notes"])
            self.assertEqual(self.client.put("/inbound/calls/in-1/assistant-notes", json=payload, headers=headers).status_code, 409)
            self.assertEqual(self.client.put("/inbound/calls/out-1/assistant-notes", json=payload, headers=headers).status_code, 404)
            self.assertEqual(self.client.put("/inbound/calls/missing/assistant-notes", json=payload, headers=headers).status_code, 404)
            response = self.client.put("/inbound/calls/in-1/assistant-notes", json={"notes": "", "previous_notes": payload["notes"]}, headers=headers)
            self.assertIsNone(response.json()["assistant_notes"])
        with self.session() as db:
            self.assertIsNone(db.query(CallLog).filter_by(call_id="in-1").one().assistant_notes)

    def test_migration_adds_nullable_column(self):
        migration = importlib.import_module("migrations.versions.b84f12c9e6a3_add_assistant_call_notes")
        engine = create_engine("sqlite://")
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE call_logs (id INTEGER PRIMARY KEY)"))
                with patch.object(migration, "op", Operations(MigrationContext.configure(conn))):
                    migration.upgrade()
                    migration.upgrade()
                self.assertIn("assistant_notes", {c["name"] for c in inspect(conn).get_columns("call_logs")})
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
