"""Ending a call must not discard an intake answer or new concern."""
import unittest
from unittest.mock import MagicMock, patch

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from app.agent import graph as inbound
from app.agent.booking import flow
from app.agent.booking import nodes as booking
from app.agent.shared.closing import is_standalone_closing


TREATMENT_QUESTION = "କିଛି ଔଷଧ, ବ୍ୟାଣ୍ଡେଜ୍, କିମ୍ବା ଅନ୍ୟ କେଉଁସି ଚିକିତ୍ସା ନେଇଥିଲେ କି?"
TREATMENT_ANSWER = (
    "ନା ନା ମୁଁ ବାସ୍ ଖାଲି X-ray କରିଥିଲି ଆଉ ଗରମ ପାଣି ସେକ ଦେଇଥିଲି "
    "ସେଇଟା ଆଉ କିଛି ନାହିଁ।"
)


class ClosingSafetyTests(unittest.TestCase):
    def state(self, text, prior=TREATMENT_QUESTION):
        return {
            "caller_type": "new", "identity_stage": "complete", "urgency": "routine",
            "turn_level": "routine",
            "messages": [AIMessage(content=prior), HumanMessage(content=text)],
        }

    def test_treatment_details_are_not_a_goodbye(self):
        self.assertFalse(is_standalone_closing(TREATMENT_ANSWER))
        self.assertEqual(inbound.route_after_urgency(self.state(TREATMENT_ANSWER)), "assistant")

    def test_nothing_else_after_treatment_question_is_processed(self):
        self.assertEqual(inbound.route_after_urgency(self.state("nothing else")), "assistant")
        self.assertEqual(inbound.route_after_urgency(self.state("goodbye")), "finish_call")

    def test_closing_with_new_concern_is_not_suppressed(self):
        for text in ("nothing else but my pain is worse", "bye but I need help",
                     "that's all, but will I need surgery?"):
            self.assertFalse(is_standalone_closing(text), text)
            self.assertEqual(inbound.route_after_urgency(self.state(text)), "assistant", text)

    def test_complete_treatment_turn_is_saved_before_booking_offer(self):
        model = MagicMock()
        model.bind_tools.return_value.invoke.return_value = AIMessage(
            content="", tool_calls=[{
                "name": "request_callback",
                "args": {
                    "condition": "right leg injury",
                    "urgency": "routine",
                    "prior_treatment": "X-ray and warm compress",
                },
                "id": "save-one", "type": "tool_call",
            }],
        )
        with patch("app.agent.intake.nodes.get_llm", return_value=model), \
             patch("app.agent.intake.nodes.classify", return_value="routine"), \
             patch("app.agent.intake.tools.upsert_inquiry", return_value=True) as save, \
             patch("app.agent.intake.tools._ensure_callback", return_value=True), \
             patch("app.agent.intake.tools._missing_intake", return_value=[]):
            result = inbound.build_graph(MemorySaver()).invoke(
                self.state(TREATMENT_ANSWER),
                {"configurable": {"thread_id": "treatment-test", "caller_phone": "test"}},
            )
        self.assertEqual(save.call_args.kwargs["prior_treatment"], "X-ray and warm compress")
        self.assertEqual(result["phase"], flow.PHASE_OFFER)
        self.assertNotEqual(result.get("action"), "end")

    def test_reported_followup_goodbyes_are_recognized(self):
        phrases = (
            "ନାଇଁ ନାଇଁ, thank you. ଆଉ କିଛି ନାଇଁ, ବାସ ଏତିକି ଥିଲା।",
            "ନାଇଁ, ବାସ୍ ସେତିକି ଥିଲା।",
            "ନା ନା, ଆଉ କିଛି ପଚାରିବାର ନାହିଁ, ମତେ ସେତିକି ଥିଲା, thank you.",
        )
        for text in phrases:
            with self.subTest(text=text), patch.object(booking, "classify_anything_else") as classify:
                result = booking.booking_flow({
                    "phase": flow.PHASE_ANYTHING_ELSE,
                    "anything_expect_detail": True,
                    "messages": [HumanMessage(content=text)],
                })
                self.assertEqual(result.get("action"), "end")
                classify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
