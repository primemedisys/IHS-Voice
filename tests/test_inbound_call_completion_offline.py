"""Call completion safety checks without a provider, LLM, or real database."""
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models.call_logs import CallLog
from app.models.call_summary import CallSummary
from app.services.inbound import call_logs, summary
from app.scripts import reconcile_patient_calls as reconcile
from app.models.patient import Patient
from app.models.caller import Caller
from app.voice.session import CallSession


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        CallLog.__table__.create(self.engine)
        CallSummary.__table__.create(self.engine)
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
        self.patches = [patch.object(call_logs, "get_session", session), patch.object(summary, "get_session", session)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.engine.dispose)
        with session() as db:
            db.add(CallLog(call_id="short", caller_phone="+111", direction="inbound"))

    def log(self):
        with self.session() as db:
            return db.scalar(select(CallLog).where(CallLog.call_id == "short"))

    def test_no_messages_marks_ended(self):
        graph = SimpleNamespace(get_state=lambda _: SimpleNamespace(values={}))
        self.assertIsNone(summary.finish_call(graph, "short"))
        self.assertIsNotNone(self.log().ended_at)

    def test_handoff_does_not_mark_ended(self):
        graph = SimpleNamespace(get_state=lambda _: SimpleNamespace(values={}))
        summary.finish_call(graph, "short", mark_ended=False)
        self.assertIsNone(self.log().ended_at)

    def test_existing_summary_still_closes_log(self):
        with self.session() as db:
            db.add(CallSummary(call_id="short", summary="Existing", urgency="routine"))
        self.assertEqual(summary.finish_call(None, "short"), "Existing")
        self.assertIsNotNone(self.log().ended_at)

    def test_mark_ended_preserves_existing_end(self):
        when = datetime(2024, 1, 1, tzinfo=timezone.utc)
        with self.session() as db:
            db.scalar(select(CallLog).where(CallLog.call_id == "short")).ended_at = when
        call_logs.mark_call_ended("short")
        self.assertEqual(self.log().ended_at.replace(tzinfo=timezone.utc), when)


class SessionCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_summary_failure_still_closes_non_transferred_call(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session.call_id = "call"
        with patch("app.voice.session.summary_service.finish_call", side_effect=RuntimeError("graph unavailable")), \
             patch("app.voice.session.call_service.mark_call_ended") as close:
            await session._finish()
            close.assert_called_once_with("call")

    async def test_transfer_does_not_close_call_when_stream_ends(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session.call_id = "call"
        session._handoff_in_progress = True
        with patch("app.voice.session.summary_service.finish_call") as finish, \
             patch("app.voice.session.call_service.mark_call_ended") as close:
            await session._finish()
            self.assertFalse(finish.call_args.args[-1])
            close.assert_not_called()


class ReconcileTests(unittest.TestCase):
    def test_only_provider_confirmed_ended_calls_are_updated(self):
        engine = create_engine("sqlite://")
        for table in (Patient.__table__, Caller.__table__, CallLog.__table__):
            table.create(engine)
        @contextmanager
        def session():
            with Session(engine, expire_on_commit=False) as db:
                try:
                    yield db
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
        with session() as db:
            db.add(Patient(id=1, full_name="Test", phone_number="+111"))
            db.add_all([
                CallLog(call_id="ended", caller_phone="+111", patient_id=1, started_at=datetime(2024, 1, 1, tzinfo=timezone.utc)),
                CallLog(call_id="ongoing", caller_phone="+111", patient_id=1, started_at=datetime(2024, 1, 1, tzinfo=timezone.utc)),
            ])
        class Calls:
            def get(self, call_id):
                if call_id == "ongoing":
                    return SimpleNamespace(call_uuid=call_id, end_time=None)
                return SimpleNamespace(call_uuid=call_id, end_time="2024-01-01 00:01:00+00:00")
        client = SimpleNamespace(calls=Calls())
        with patch.object(reconcile, "get_session", session):
            self.assertEqual(reconcile.reconcile_patient_calls(1, client), {"verified": 1, "unresolved": 1, "updated": 0})
            self.assertEqual(reconcile.reconcile_patient_calls(1, client, apply=True), {"verified": 1, "unresolved": 1, "updated": 1})
        with session() as db:
            self.assertIsNotNone(db.scalar(select(CallLog).where(CallLog.call_id == "ended")).ended_at)
            self.assertIsNone(db.scalar(select(CallLog).where(CallLog.call_id == "ongoing")).ended_at)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
