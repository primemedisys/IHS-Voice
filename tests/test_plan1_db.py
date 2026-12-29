"""Plan 1 integration checks. Run ONLY on the disposable plan1_test database."""
import json
import os
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import HumanMessage
from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from app.config import settings
from app.database import get_session
from app.models.caller import Caller
from app.models.patient import Patient
from app.models.callback import Callback
from app.models.inbound_inquiry import InboundInquiry
from app.agent.identity import nodes
from app.agent.intake.tools import request_callback
from app.agent.identity.lookup import LocationTurn
from app.agent.shared import loader
from app.services.shared import bot_config, caller_decisions, patient_admin


@unittest.skipUnless(
    os.environ.get("PLAN1_TEST_DB") == "1"
    and make_url(settings.sqlalchemy_url).database == "plan1_test",
    "requires explicitly selected disposable plan1_test database",
)
class Plan1DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.token = uuid.uuid4().hex
        self.phone = "+91" + str(int(self.token[:10], 16) % 10**10).zfill(10)

    def test_caller_approval_and_editable_location(self):
        with get_session() as db:
            caller = Caller(phone=self.phone, name="Plan One", age=35, location="Nayapali")
            db.add(caller)
            db.flush()
            caller_id = caller.id
        approved = caller_decisions.approve_caller(caller_id)
        patient_id = approved["patient_id"]
        self.assertEqual(patient_admin.get_profile(patient_id)["location"], "Nayapali")
        patient_admin.update_patient(patient_id, {"location": "Unit 4"}, "test")
        self.assertEqual(patient_admin.get_profile(patient_id)["location"], "Unit 4")

    def test_existing_location_saved_only_after_verification(self):
        with get_session() as db:
            patient = Patient(full_name="Verified Test", phone_number=self.phone, age=35)
            db.add(patient)
            db.flush()
            patient_id = patient.id
        state = {"patient_id": patient_id, "is_verified": True,
                 "messages": [HumanMessage("Unit 6")]}
        with patch.object(nodes, "extract_location_turn", return_value=LocationTurn(location="Unit 6")):
            self.assertFalse(nodes.collect_existing_location(state)["location_pending"])
        with get_session() as db:
            self.assertEqual(db.get(Patient, patient_id).location, "Unit 6")
            db.get(Patient, patient_id).location = "Staff edit"
        with patch.object(nodes, "extract_location_turn", return_value=LocationTurn(location="Old area")):
            nodes.collect_existing_location(state)
        with get_session() as db:
            self.assertEqual(db.get(Patient, patient_id).location, "Staff edit")

    def test_database_reply_update_visible_on_next_refresh(self):
        path = Path(__file__).resolve().parents[1] / "data" / "fixed_replies.json"
        replies = json.loads(path.read_text(encoding="utf-8"))
        bot_config.save_config("fixed_replies", replies, "test")
        loader.refresh_db_config()
        self.assertEqual(loader.pick_reply("ask_how_help", "en"), replies["ask_how_help"]["en"])
        replies["ask_how_help"]["en"] = "Updated in test database."
        bot_config.save_config("fixed_replies", replies, "another process")
        loader.refresh_db_config()
        self.assertEqual(loader.pick_reply("ask_how_help", "en"), "Updated in test database.")

    def test_injury_details_correction_and_single_inquiry(self):
        call_id = "plan1-" + self.token
        cfg = {"configurable": {"thread_id": call_id, "caller_phone": self.phone}}
        first = request_callback.func(
            "left knee pain and swelling", "routine", cfg,
            started_when="two weeks", severity="moderate",
        )
        self.assertIn("prior_treatment", first)
        second = request_callback.func(
            "right knee pain and swelling", "routine", cfg, prior_treatment="none",
        )
        self.assertIn("Intake complete", second)
        with get_session() as db:
            inquiry = db.scalar(select(InboundInquiry).where(InboundInquiry.call_id == call_id))
            self.assertEqual(inquiry.condition, "right knee pain and swelling")
            self.assertEqual(inquiry.started_when, "two weeks")
            self.assertEqual(inquiry.severity, "moderate")
            self.assertEqual(inquiry.prior_treatment, "none")
            self.assertEqual(db.scalar(select(func.count()).select_from(InboundInquiry).where(
                InboundInquiry.call_id == call_id)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(Callback).where(
                Callback.call_id == call_id)), 1)


if __name__ == "__main__":
    unittest.main()
