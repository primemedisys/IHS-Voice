"""Requested callback time is a staff task, not an appointment request."""
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from langchain_core.messages import HumanMessage

from app.agent.booking.flow import Slot
from app.agent.booking.nodes import _respond_to_question
from app.agent.intake import tools as intake_tools
from app.agent.shared.loader import set_reply_language
from app.models.callback import Callback
from app.models.inbound_inquiry import InboundInquiry
from app.services.inbound import booking_request


class CallbackSlotTests(unittest.TestCase):
    def test_callback_time_does_not_overwrite_appointment_request(self):
        engine = create_engine("sqlite://")
        InboundInquiry.__table__.create(engine)
        Callback.__table__.create(engine)
        self.addCleanup(engine.dispose)

        @contextmanager
        def session():
            with Session(engine) as db:
                try:
                    yield db
                    db.commit()
                except Exception:
                    db.rollback()
                    raise

        with session() as db:
            db.add(InboundInquiry(call_id="test", phone="+10000000000", preferred_slot_text="Visit Monday"))
            db.add(Callback(call_id="test", phone="+10000000000", issue="Visit",
                            urgency="routine", status="pending", reason="appointment_request",
                            preferred_slot="Visit Monday"))
        with patch.object(booking_request, "get_session", session):
            self.assertTrue(booking_request.save_preferred_callback("test", "", Slot(), "Call Tuesday"))
            self.assertTrue(booking_request.save_preferred_callback("test", "", Slot(), "Call Wednesday"))
        with session() as db:
            inquiry = db.scalar(select(InboundInquiry).where(InboundInquiry.call_id == "test"))
            rows = db.scalars(select(Callback).where(Callback.call_id == "test")).all()
            self.assertEqual(inquiry.preferred_slot_text, "Visit Monday")
            self.assertEqual(len(rows), 2)
            self.assertEqual({row.reason: row.preferred_slot for row in rows},
                             {"appointment_request": "Visit Monday", "callback_request": "Call Wednesday"})

    def test_booking_phase_clinical_question_creates_pending_task(self):
        engine = create_engine("sqlite://")
        Callback.__table__.create(engine)
        self.addCleanup(engine.dispose)

        @contextmanager
        def session():
            with Session(engine) as db:
                try:
                    yield db
                    db.commit()
                except Exception:
                    db.rollback()
                    raise

        set_reply_language("en")
        state = {"messages": [HumanMessage(content="Will I need surgery?")], "is_verified": False}
        config = {"configurable": {"thread_id": "test", "caller_phone": "+10000000000"}}
        with patch.object(intake_tools, "get_session", session), \
             patch.object(intake_tools, "find_caller_id", return_value=None):
            self.assertIn("noted", _respond_to_question(state, config).lower())
            self.assertIn("noted", _respond_to_question(state, config).lower())
        with session() as db:
            tasks = db.scalars(select(Callback).where(Callback.call_id == "test")).all()
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0].issue, "Will I need surgery?")
            self.assertEqual(tasks[0].status, "pending")


if __name__ == "__main__":
    unittest.main()
