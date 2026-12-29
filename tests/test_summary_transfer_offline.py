import unittest
from contextlib import contextmanager
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models.callback import Callback
from app.models.call_summary import CallSummary
from app.models.inbound_inquiry import InboundInquiry
from app.voice import call_wrapup

from app.services.inbound.summary_transfer import apply_transfer_status


class TransferSummaryTests(unittest.TestCase):
    def test_false_connected_claim_is_replaced_by_recorded_status(self):
        text = "Caller had leg pain; call was connected to the doctor’s assistant and requested a visit."
        result = apply_transfer_status(text, "none")
        self.assertNotIn("call was connected", result)
        self.assertIn("leg pain", result)
        self.assertIn("Assistant connection: No transfer recorded.", result)

    def test_pending_and_confirmed_are_distinct_and_update_cleanly(self):
        first = apply_transfer_status("Leg pain.", "requested")
        self.assertIn("not yet confirmed", first)
        final = apply_transfer_status(first, "connected")
        self.assertEqual(final.count("Assistant connection:"), 1)
        self.assertIn("Connected (reported by provider)", final)
        self.assertNotIn("not yet confirmed", final)

    def test_missing_status_is_not_treated_as_no_transfer(self):
        self.assertIn("unavailable or unconfirmed", apply_transfer_status("Leg pain.", None))

    def test_late_provider_result_updates_existing_summary(self):
        engine = create_engine("sqlite://")
        for table in (InboundInquiry.__table__, Callback.__table__, CallSummary.__table__):
            table.create(engine)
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
            db.add(InboundInquiry(call_id="test", phone="+10000000000", transfer_status="requested"))
            db.add(CallSummary(call_id="test", summary=apply_transfer_status("Leg pain.", "requested"),
                               urgency="routine"))
        with patch.object(call_wrapup, "get_session", session):
            self.assertTrue(call_wrapup.finish_receptionist_attempt("test", True))
        with session() as db:
            saved = db.scalar(select(CallSummary).where(CallSummary.call_id == "test"))
            self.assertIn("Connected (reported by provider)", saved.summary)
            self.assertNotIn("not yet confirmed", saved.summary)


if __name__ == "__main__":
    unittest.main()
