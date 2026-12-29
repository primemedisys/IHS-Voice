"""No-network checks for uncertain receptionist transfer outcomes."""
import asyncio
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from requests.exceptions import Timeout
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models.callback import Callback
from app.models.call_summary import CallSummary
from app.models.inbound_inquiry import InboundInquiry
from app.telephony.plivo import plivo_adapter
from app.voice import call_wrapup, session as voice


class TransferStatusTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        for table in (InboundInquiry.__table__, Callback.__table__, CallSummary.__table__):
            table.create(self.engine)
        self.addCleanup(self.engine.dispose)

        @contextmanager
        def session():
            with Session(self.engine) as db:
                try:
                    yield db
                    db.commit()
                except Exception:
                    db.rollback()
                    raise

        self.db_session = session
        with session() as db:
            db.add(InboundInquiry(call_id="test", phone="+12025550100", transfer_status="requested"))
            db.add(CallSummary(call_id="test", summary="Test summary.", urgency="routine"))
            db.add(Callback(call_id="test", phone="+12025550100", issue="Other question",
                            reason="medical_question", urgency="routine", status="pending"))

    def test_timeout_then_late_success_updates_status_without_losing_other_tasks(self):
        with patch.object(call_wrapup, "get_session", self.db_session):
            self.assertEqual(call_wrapup.mark_transfer_unknown("test"), "unknown")
            self.assertEqual(call_wrapup.mark_transfer_unknown("test"), "unknown")
            self.assertTrue(call_wrapup.finish_receptionist_attempt("test", True))
            self.assertEqual(call_wrapup.mark_transfer_unknown("test"), "connected")
        with self.db_session() as db:
            inquiry = db.scalar(select(InboundInquiry).where(InboundInquiry.call_id == "test"))
            callbacks = list(db.scalars(select(Callback).order_by(Callback.id)))
            summary = db.scalar(select(CallSummary).where(CallSummary.call_id == "test"))
            self.assertEqual(inquiry.transfer_status, "connected")
            self.assertEqual(len(callbacks), 2)
            self.assertEqual(callbacks[0].status, "pending")
            self.assertEqual(callbacks[1].status, "done")
            self.assertIn("Connected (reported by provider)", summary.summary)

    def test_timeout_then_confirmed_failure_keeps_one_followup(self):
        with patch.object(call_wrapup, "get_session", self.db_session):
            self.assertEqual(call_wrapup.mark_transfer_unknown("test"), "unknown")
            self.assertTrue(call_wrapup.finish_receptionist_attempt("test", False))
            self.assertTrue(call_wrapup.finish_receptionist_attempt("test", False))
        with self.db_session() as db:
            inquiry = db.scalar(select(InboundInquiry).where(InboundInquiry.call_id == "test"))
            callbacks = list(db.scalars(select(Callback).order_by(Callback.id)))
            self.assertEqual(inquiry.transfer_status, "failed")
            self.assertEqual(len(callbacks), 2)
            self.assertEqual(callbacks[1].reason, "receptionist_unavailable")
            self.assertEqual(callbacks[1].status, "pending")


class TransferRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_transfer_uses_one_post_with_configured_timeout(self):
        adapter = plivo_adapter.PlivoAdapter()
        client = MagicMock()
        factory = MagicMock()
        factory.return_value.__enter__.return_value = client
        with patch.object(plivo_adapter.plivo, "RestClient", factory), \
             patch.object(plivo_adapter.settings, "PLIVO_AUTH_ID", "test"), \
             patch.object(plivo_adapter.settings, "PLIVO_AUTH_TOKEN", "test"), \
             patch.object(plivo_adapter.settings, "PLIVO_TRANSFER_API_TIMEOUT_SECONDS", 10):
            await adapter.transfer_call("test-call", "https://example.test/receptionist")
        self.assertEqual(factory.call_args.kwargs["timeout"], 10)
        client.request.assert_called_once_with(
            "POST", ("Call", "test-call"),
            {"legs": "aleg", "aleg_url": "https://example.test/receptionist", "aleg_method": "POST"},
        )

    async def test_timed_out_post_is_not_retried_and_is_timed(self):
        adapter = plivo_adapter.PlivoAdapter()
        client = MagicMock()
        client.request.side_effect = Timeout("test timeout")
        factory = MagicMock()
        factory.return_value.__enter__.return_value = client
        with patch.object(plivo_adapter.plivo, "RestClient", factory), \
             patch.object(plivo_adapter.settings, "PLIVO_AUTH_ID", "test"), \
             patch.object(plivo_adapter.settings, "PLIVO_AUTH_TOKEN", "test"), \
             self.assertLogs("voice.plivo", level="INFO") as logs:
            with self.assertRaises(Timeout):
                await adapter.transfer_call("test-call", "https://example.test/receptionist")
        client.request.assert_called_once()
        self.assertIn("transfer API operation", "\n".join(logs.output))
        self.assertNotIn("test-call", "\n".join(logs.output))

    def make_session(self, transfer):
        adapter = SimpleNamespace(name="plivo", transfer_call=AsyncMock(side_effect=transfer))
        session = voice.CallSession(SimpleNamespace(), MagicMock(), None, adapter)
        session.call_id = "test-call"
        session.phone = "+12025550100"
        session._wait_played = AsyncMock(return_value=True)
        session._close_stream = AsyncMock()
        session._resume_booking = AsyncMock()
        return session

    async def test_timeout_is_unknown_and_never_retried(self):
        session = self.make_session(Timeout("test timeout"))
        with patch.object(voice, "save_snapshot", return_value=True), \
             patch.object(voice, "mark_transfer_unknown", return_value="unknown") as unknown, \
             patch.object(voice, "finish_receptionist_attempt") as finish:
            await session._connect_receptionist("marker")
        session.adapter.transfer_call.assert_awaited_once()
        unknown.assert_called_once_with("test-call")
        finish.assert_not_called()
        session._resume_booking.assert_awaited_once_with(uncertain=True)

    async def test_confirmed_provider_rejection_uses_failed_fallback(self):
        session = self.make_session(voice.PlivoValidationError("test rejection"))
        with patch.object(voice, "save_snapshot", return_value=True), \
             patch.object(voice, "mark_transfer_unknown") as unknown, \
             patch.object(voice, "finish_receptionist_attempt", return_value=True) as finish:
            await session._connect_receptionist("marker")
        session.adapter.transfer_call.assert_awaited_once()
        unknown.assert_not_called()
        finish.assert_called_once_with("test-call", False)
        session._resume_booking.assert_awaited_once_with()

    async def test_accepted_transfer_closes_stream(self):
        session = self.make_session(None)
        with patch.object(voice, "save_snapshot", return_value=True):
            await session._connect_receptionist("marker")
        session.adapter.transfer_call.assert_awaited_once()
        session._close_stream.assert_awaited_once()
        session._resume_booking.assert_not_awaited()

    async def test_session_close_cancels_pending_silence_and_filler(self):
        class ClosedSocket:
            async def iter_text(self):
                if False:
                    yield ""

        session = voice.CallSession(ClosedSocket(), None, None, SimpleNamespace())
        session._finish = AsyncMock()
        silence = asyncio.create_task(asyncio.Event().wait())
        filler = asyncio.create_task(asyncio.Event().wait())
        session._silence_task = silence
        session._filler_task = filler
        await session.run()
        self.assertTrue(silence.cancelled())
        self.assertTrue(filler.cancelled())
        session._finish.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
