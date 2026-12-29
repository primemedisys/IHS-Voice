"""Offline voicemail checks: no external calls or real database."""
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.services.outbound import appointments
from app.routes.v1 import appointments as appointment_routes
from app.voice.session import CallSession
from app.voice.voicemail import likely_voicemail


@contextmanager
def session_for(session):
    yield session


class VoicemailTests(unittest.TestCase):
    def test_conservative_greetings(self):
        self.assertTrue(likely_voicemail(
            "Your call has been forwarded to voicemail. The person you're trying to reach is not available."
        ))
        self.assertTrue(likely_voicemail("Please leave a message after the tone."))
        self.assertTrue(likely_voicemail("Please leave a message."))
        self.assertFalse(likely_voicemail("Can you leave a message with the clinic?"))
        self.assertFalse(likely_voicemail("Yes, I am the patient."))
        self.assertFalse(likely_voicemail(""))

    def test_voicemail_is_unanswered_and_uses_existing_retry_policy(self):
        appointment = SimpleNamespace(status="calling", attempts=1, patient_name="Test")
        attempt = SimpleNamespace(provider_call_id="call-1", outcome=None, answered=None)
        db = Mock()
        db.scalar.return_value = appointment
        with patch.object(appointments, "get_session", side_effect=lambda: session_for(db)), \
             patch.object(appointments, "_latest_attempt", return_value=attempt), \
             patch.object(appointments.settings, "OUTBOUND_MAX_ATTEMPTS", 3):
            self.assertTrue(appointments.mark_voicemail(1, "call-1"))
        self.assertEqual((attempt.outcome, attempt.answered), ("voicemail", False))
        self.assertEqual(appointment.status, "pending")
        self.assertIsNotNone(appointment.next_attempt_at)

    def test_wrong_or_old_call_is_not_marked(self):
        appointment = SimpleNamespace(status="calling", attempts=1)
        attempt = SimpleNamespace(provider_call_id="new-call", outcome=None)
        db = Mock()
        db.scalar.return_value = appointment
        with patch.object(appointments, "get_session", side_effect=lambda: session_for(db)), \
             patch.object(appointments, "_latest_attempt", return_value=attempt):
            self.assertFalse(appointments.mark_voicemail(1, "old-call"))
        self.assertEqual(appointment.status, "calling")
        self.assertIsNone(attempt.outcome)

    def test_answered_hangup_does_not_overwrite_voicemail(self):
        appointment = SimpleNamespace(status="pending")
        attempt = SimpleNamespace(outcome="voicemail", answered=False,
                                  hangup_cause=None, duration_seconds=None)
        db = Mock()
        db.get.return_value = appointment
        db.scalar.return_value = attempt
        with patch.object(appointments, "get_session", side_effect=lambda: session_for(db)):
            appointments.finish_attempt(1, True, "completed", "NORMAL_CLEARING", 10, "call-1")
        self.assertEqual((attempt.outcome, attempt.answered), ("voicemail", False))
        self.assertEqual(appointment.status, "pending")
        self.assertEqual(attempt.duration_seconds, 10)

    def test_request_uuid_does_not_overwrite_early_answer_uuid(self):
        appointment = SimpleNamespace(call_uuid="real-call")
        attempt = SimpleNamespace(provider_call_id="real-call")
        db = Mock()
        db.get.return_value = appointment
        with patch.object(appointments, "get_session", side_effect=lambda: session_for(db)), \
             patch.object(appointments, "_latest_attempt", return_value=attempt):
            appointments.set_call_uuid(1, "request-uuid")
        self.assertEqual(attempt.provider_call_id, "real-call")
        self.assertEqual(appointment.call_uuid, "real-call")

    def test_history_marks_the_voicemail_call(self):
        from datetime import datetime, timezone
        log = SimpleNamespace(call_id="call-1", started_at=datetime.now(timezone.utc), ended_at=None)
        attempt = SimpleNamespace(provider_call_id="call-1", outcome="voicemail")
        db = Mock()
        db.get.return_value = True
        db.scalars.side_effect = [[log], [], [attempt], []]
        with patch.object(appointment_routes, "get_session", side_effect=lambda: session_for(db)):
            rows = appointment_routes.get_appointment_calls(1)
        self.assertEqual(rows[0]["attempt_outcome"], "voicemail")


class VoicemailSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_detected_before_identity_ends_without_agent_reply(self):
        session = CallSession(Mock(), None, None, Mock())
        session.mode = "reminder"
        session.appt_id = 1
        session.call_id = "call-1"
        session._transcribe = AsyncMock(return_value=SimpleNamespace(
            text="Your call has been forwarded to voicemail.", language="en"))
        session._note_caller_text = Mock()
        session._run_agent = AsyncMock()
        session._cancel_filler = AsyncMock()
        session._hangup = AsyncMock()
        session._close_stream = AsyncMock()
        with patch.object(appointments, "mark_voicemail", return_value=True) as saved, \
             patch("app.voice.session.settings.FILLER_ENABLED", False):
            await session._handle_turn(b"audio")
        saved.assert_called_once_with(1, "call-1")
        session._run_agent.assert_not_awaited()
        session._hangup.assert_awaited_once()
        session._close_stream.assert_awaited_once()

    async def test_after_verified_identity_is_not_treated_as_voicemail(self):
        session = CallSession(Mock(), None, None, Mock())
        session.mode = "reminder"
        session._reminder_identity_verified = True
        session._transcribe = AsyncMock(return_value=SimpleNamespace(
            text="Please leave a message after the tone.", language="en"))
        session._note_caller_text = Mock()
        session._run_agent = AsyncMock(return_value=None)
        session._cancel_filler = AsyncMock()
        with patch.object(appointments, "mark_voicemail") as saved, \
             patch("app.voice.session.settings.FILLER_ENABLED", False):
            await session._handle_turn(b"audio")
        saved.assert_not_called()
        session._run_agent.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
