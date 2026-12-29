"""Unicode and false-positive checks for configured emergency phrases."""
import unittest
from unittest.mock import patch

from langchain_core.messages import HumanMessage
from app.agent.graph import route_after_urgency
from app.agent.intake.nodes import urgency_check
from app.agent.shared import rules


class EmergencyRuleTests(unittest.TestCase):
    def test_unicode_phrases_and_priority(self):
        configured = {
            "emergency": ["ଭାରି ରକ୍ତସ୍ରାବ", "तेज रक्तस्राव", "heavy bleeding"],
            "urgent": ["ଜ୍ୱର", "बुखार", "new swelling"],
        }
        with patch.object(rules, "load_rules", return_value=configured):
            self.assertEqual(rules.classify("ଭାରି ରକ୍ତସ୍ରାବ"), "emergency")
            self.assertEqual(rules.classify("मुझे तेज रक्तस्राव है"), "emergency")
            self.assertEqual(rules.classify("HEAVY BLEEDING!"), "emergency")
            self.assertEqual(rules.classify("ଜ୍ୱର"), "urgent")
            self.assertEqual(rules.classify("मुझे बुखार है"), "urgent")
            self.assertEqual(rules.classify("hello"), "routine")

    def test_empty_or_punctuation_rules_never_match(self):
        with patch.object(rules, "load_rules", return_value={"emergency": ["", "!!!"], "urgent": []}):
            for text in ("hello", "ଭାରି ରକ୍ତସ୍ରାବ", ""):
                self.assertEqual(rules.classify(text), "routine")

    def test_english_phrase_boundaries_and_apostrophes(self):
        with patch.object(rules, "load_rules", return_value={
            "emergency": ["numb", "cant walk"], "urgent": ["swollen"],
        }):
            self.assertEqual(rules.classify("number"), "routine")
            self.assertEqual(rules.classify("I can't walk"), "emergency")
            self.assertEqual(rules.classify("numb and swollen"), "emergency")

    def test_configured_odia_emergency_routes_before_identity(self):
        with patch.object(rules, "load_rules", return_value={
            "emergency": ["ଭାରି ରକ୍ତସ୍ରାବ"], "urgent": [],
        }):
            level = urgency_check({"messages": [HumanMessage(content="ଭାରି ରକ୍ତସ୍ରାବ")]})
        self.assertEqual(level["turn_level"], "emergency")
        self.assertEqual(route_after_urgency({**level, "caller_type": "new"}), "escalate")


if __name__ == "__main__":
    unittest.main()
