"""Focused offline checks for the Plan 1 changes."""
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import HumanMessage
from app.agent import graph
from app.agent.identity import nodes
from app.agent.identity.lookup import IdentityTurn, LocationTurn, extract_location_turn, quick_new_caller_name
from app.agent.shared.loader import invalidate, set_reply_language
from app.agent.shared.age import quick_age, quick_confirmation
from app.speech.cache import fixed_pieces
from app.telephony.base import StreamEvent
from app.voice.session import CallSession


class IdentityTests(unittest.TestCase):
    def setUp(self):
        set_reply_language("en")

    def state(self, text, **values):
        return {"messages": [HumanMessage(text)], **values}

    def test_natural_confirmation_phrases_without_losing_corrections(self):
        for text in ("yes", "yeah", "yup", "okk", "hnn", "hmm yes", "हाँ ठीक",
                     "हाँ हाँ बिलकुल", "\u0b39\u0b01 \u0b39\u0b01", "ଆଜ୍ଞା ହଁ",
                     "ହଁ ଠିକ୍ ଅଛି।", "ਬਿਲਕੁਲ।"):
            self.assertEqual(quick_confirmation(text), "yes", text)
        for text in ("naa", "no", "nuh", "yeah no", "yeha no", "नाही", "ନାଇଁ"):
            self.assertEqual(quick_confirmation(text), "no", text)
        for text in ("hmm", "yes but my age is 36", "no my name is Sam"):
            self.assertEqual(quick_confirmation(text), "unclear", text)

    def test_natural_yes_advances_without_model(self):
        with patch.object(nodes, "extract_identity_turn") as extract:
            result = nodes.collect_new_identity(
                self.state("हाँ ठीक", identity_stage="new_confirm_age", given_name="Sam", given_age=22)
            )
        self.assertEqual(result["identity_stage"], "new_location")
        extract.assert_not_called()

    def test_logged_odia_confirmation_skips_model(self):
        with patch.object(nodes, "extract_identity_turn") as extract:
            result = nodes.collect_new_identity(
                self.state("ହଁ ଠିକ୍ ଅଛି।", identity_stage="new_confirm_age",
                           given_name="Sam", given_age=24)
            )
        self.assertEqual(result["identity_stage"], "new_location")
        extract.assert_not_called()

    def test_clear_age_phrases_skip_model_without_accepting_other_numbers(self):
        for text, expected in (
            ("ଆଉ ମତେ 24 ବର୍ଷ", 24), ("ମୋ ବୟସ ହେଲା 22 ବର୍ଷ।", 22),
            ("ମୋ age ହେଲା 23.", 23), ("ମୋର age ନା 22.", 22),
            ("Amar age hela 23", 23),
        ):
            self.assertEqual(quick_age(text), expected)
            with patch.object(nodes, "extract_identity_turn") as extract:
                result = nodes.collect_new_identity(
                    self.state(text, identity_stage="new_age", given_name="Sam")
                )
            self.assertEqual(result["given_age"], expected)
            extract.assert_not_called()
        for text in ("ମୋ ପାଦ 3 ଦିନ", "24 but actually 25", "ମତେ 130 ବର୍ଷ",
                     "ମୋ age ହେଲା 23 but actually 24"):
            self.assertIsNone(quick_age(text))

    def test_bare_hmm_does_not_confirm_identity(self):
        with patch.object(nodes, "extract_identity_turn") as extract:
            result = nodes.collect_new_identity(
                self.state("hmm", identity_stage="new_confirm_age", given_name="Sam", given_age=22)
            )
        self.assertNotEqual(result.get("identity_stage"), "new_location")
        extract.assert_not_called()

    def test_name_and_age_confirmation_and_location(self):
        with patch.object(nodes, "extract_identity_turn", return_value=IdentityTurn(full_name="Subham Pratap", age=35)):
            first = nodes.collect_new_identity(self.state("Subham Pratap, 35"))
        self.assertIn("Subham Pratap", first["messages"][0].content)
        self.assertIn("35", first["messages"][0].content)
        confirmed = nodes.collect_new_identity(self.state("yes", **{k: v for k, v in first.items() if k != "messages"}))
        self.assertEqual(confirmed["identity_stage"], "new_location")
        with patch.object(nodes, "extract_location_turn", return_value=LocationTurn(location="Nayapali")):
            result = nodes.collect_new_identity(self.state("Nayapali", **{k: v for k, v in confirmed.items() if k != "messages"}))
        self.assertEqual(result["location"], "Nayapali")
        self.assertEqual(result["identity_stage"], "complete")

    def test_explicit_latin_name_skips_model_only_for_new_caller_name(self):
        for text in ("ମୋ ନାଁ ହେଲା Shubham Pratap", "My name is Shubham Pratap."):
            with patch.object(nodes, "extract_identity_turn") as extract:
                result = nodes.collect_new_identity(self.state(text, identity_stage="new_name"))
            self.assertEqual(result["given_name"], "Shubham Pratap")
            self.assertEqual(result["identity_stage"], "new_age")
            extract.assert_not_called()

    def test_uncertain_name_turns_never_use_fast_path(self):
        for text in ("ଶୁଭମ ପ୍ରତାପ", "Shubham Pratap", "my name is Shubham Pratap and I am 23",
                     "my name is not Shubham Pratap", "my name is Shubham Pratap?",
                     "my name is leg pain", "my name is Shubham", "I don't want to say my name"):
            self.assertIsNone(quick_new_caller_name(text), text)

    def test_name_correction_still_uses_model_and_requires_confirmation(self):
        with patch.object(nodes, "extract_identity_turn",
                          return_value=IdentityTurn(full_name="Shubham Das", confirmation="no")) as extract:
            result = nodes.collect_new_identity(
                self.state("No, my name is Shubham Das", identity_stage="new_confirm_age",
                           given_name="Sam", given_age=24)
            )
        extract.assert_called_once()
        self.assertEqual(result["given_name"], "Shubham Das")
        self.assertEqual(result["identity_stage"], "new_confirm_age")

    def test_correction_reconfirmed(self):
        state = self.state("No, 36", identity_stage="new_confirm_age", given_name="Subham", given_age=35)
        with patch.object(nodes, "extract_identity_turn", return_value=IdentityTurn(age=36, confirmation="no")):
            result = nodes.collect_new_identity(state)
        self.assertEqual(result["given_name"], "Subham")
        self.assertEqual(result["given_age"], 36)
        self.assertIn("36", result["messages"][0].content)

    def test_correction_not_lost_when_reply_starts_yes(self):
        state = self.state("Yes, but 36", identity_stage="new_confirm_age", given_name="Subham", given_age=35)
        with patch.object(nodes, "extract_identity_turn", return_value=IdentityTurn(age=36, confirmation="yes")):
            result = nodes.collect_new_identity(state)
        self.assertEqual(result["identity_stage"], "new_confirm_age")
        self.assertEqual(result["given_age"], 36)

    def test_existing_location_only_after_verification_and_not_before_emergency(self):
        state = {"caller_type": "existing", "patient_id": 1, "is_verified": True,
                 "location_pending": True, "turn_level": "routine"}
        self.assertEqual(graph.route_after_urgency(state), "collect_existing_location")
        self.assertEqual(graph.route_after_urgency({**state, "turn_level": "emergency"}), "escalate")
        with patch.object(nodes, "extract_location_turn") as extract:
            nodes.collect_existing_location({**state, "is_verified": False})
            extract.assert_not_called()

    def test_declined_location_is_optional(self):
        with patch.object(nodes, "extract_location_turn", return_value=LocationTurn(refused=True)):
            result = nodes.collect_new_identity(self.state("I prefer not to say", identity_stage="new_location"))
        self.assertEqual(result["identity_stage"], "complete")
        self.assertIsNone(result["location"])

    def test_location_extractor_requests_english_spelling(self):
        client = MagicMock()
        client.with_structured_output.return_value.invoke.return_value = LocationTurn(location="Bhubaneswar")
        with patch("app.agent.identity.lookup.get_llm", return_value=client):
            result = extract_location_turn("ମୁଁ ଭୁବନେଶ୍ୱରରୁ କହୁଛି")
        self.assertEqual(result.location, "Bhubaneswar")
        prompt = client.with_structured_output.return_value.invoke.call_args.args[0][0].content
        self.assertIn("English letters and digits", prompt)
        self.assertNotIn("Keep its original wording", prompt)

    def test_non_english_script_is_not_saved_as_a_location(self):
        self.assertIsNone(LocationTurn(location="ଭୁବନେଶ୍ୱର").location)
        self.assertIsNone(LocationTurn(location="भुवनेश्वर").location)
        self.assertEqual(LocationTurn(location="  near   Unit 4  ").location, "near Unit 4")
        with patch.object(nodes, "extract_location_turn", return_value=LocationTurn(location="ଭୁବନେଶ୍ୱର")):
            result = nodes.collect_new_identity(self.state("ଭୁବନେଶ୍ୱର", identity_stage="new_location"))
        self.assertNotEqual(result.get("identity_stage"), "complete")
        self.assertNotIn("location", result)

    def test_fixed_reply_invalidation_clears_audio_index(self):
        with patch("app.speech.cache.load_replies", return_value={"x": {"en": "Hello."}}):
            fixed_pieces.cache_clear()
            fixed_pieces()
            self.assertEqual(fixed_pieces.cache_info().currsize, 1)
            invalidate("fixed_replies")
            self.assertEqual(fixed_pieces.cache_info().currsize, 0)


class GreetingTests(unittest.IsolatedAsyncioTestCase):
    async def test_greeting_media_dropped_and_no_barge_in(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session.greeting_active = True
        session.speaking = True
        session._barge_in = AsyncMock()
        await session._on_media(StreamEvent("media", audio=b"\xff" * 160))
        session._barge_in.assert_not_awaited()
        self.assertTrue(session.turns.empty())
        self.assertFalse(session.vad.in_speech)

    async def test_greeting_protected_until_playback_marker(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session.greeting_active = True
        session._greet_inbound = AsyncMock(return_value="Hello")
        session._speak = AsyncMock(return_value="reply-1")
        gate = asyncio.Event()
        async def wait(_marker):
            await gate.wait()
            return True
        session._wait_played = wait
        task = asyncio.create_task(session._greet())
        await asyncio.sleep(0)
        self.assertTrue(session.greeting_active)
        gate.set()
        await task
        self.assertFalse(session.greeting_active)


if __name__ == "__main__":
    unittest.main()
