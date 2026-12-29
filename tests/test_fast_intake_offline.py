"""Fast-path safety and routing tests without external providers."""
import unittest
from unittest.mock import MagicMock, patch

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from app.agent.graph import build_graph, route_after_tools
from app.agent.intake.fast_questions import QUESTIONS, ask_missing_intake, fast_question_field
from app.agent.intake.tools import request_callback
from app.agent.shared.loader import set_reply_language
from app.speech.cache import fixed_pieces


def state(text="It started two days ago", *, simple=True, urgency="routine",
          result="Saved. Intake still missing: severity, prior_treatment.", extra_calls=None):
    args = {"condition": "leg pain", "urgency": urgency, "simple_intake_update": simple}
    calls = [{"name": "request_callback", "args": args, "id": "one", "type": "tool_call"}]
    calls.extend(extra_calls or [])
    return {
        "urgency": urgency,
        "messages": [HumanMessage(content=text), AIMessage(content="", tool_calls=calls),
                     ToolMessage(content=result, name="request_callback", tool_call_id="one")],
    }


class FastIntakeTests(unittest.TestCase):
    def test_simple_saved_answer_skips_second_llm(self):
        data = state()
        self.assertEqual(route_after_tools(data), "ask_missing_intake")
        set_reply_language("en")
        self.assertEqual(ask_missing_intake(data)["messages"][0].content, QUESTIONS["severity"]["en"])

    def test_routine_twisted_leg_asks_only_next_missing_question(self):
        data = state("I twisted my right leg playing football",
                     result="Saved. Intake still missing: started_when, severity, prior_treatment.")
        data["messages"][1].tool_calls[0]["args"]["condition"] = "twisted right leg playing football"
        self.assertEqual(route_after_tools(data), "ask_missing_intake")
        set_reply_language("en")
        self.assertEqual(ask_missing_intake(data)["messages"][0].content, QUESTIONS["started_when"]["en"])
        data["messages"][0] = HumanMessage(content="I twisted my right leg. Can I speak to the doctor?")
        self.assertEqual(route_after_tools(data), "assistant")

    def test_uncertain_or_sensitive_messages_use_normal_assistant(self):
        for text in ("Can I speak to the doctor?", "Actually it was the left leg", "No, the left leg",
                     "Will I need surgery", "ମୋତେ ଡାକ୍ତରଙ୍କ ସହ କଥା ହେବାକୁ ଅଛି"):
            with self.subTest(text=text):
                self.assertEqual(route_after_tools(state(text)), "assistant")

    def test_ordinary_odia_accident_description_can_use_fast_path(self):
        data = state("ହଁ ମୋତେ ଆଜି ଗୋଟେ accident ଉପରେ ଟିକେ କଥା ହେବାର ଥିଲା",
                     result="Saved. Injury details missing: ask what happened and where they are hurt.")
        data["messages"][1].tool_calls[0]["args"]["injury_details_needed"] = True
        self.assertEqual(route_after_tools(data), "ask_missing_intake")

    def test_actually_only_fast_paths_after_a_description_question(self):
        data = state("actually I twisted my right leg playing football",
                     result="Saved. Intake still missing: started_when, prior_treatment.")
        self.assertEqual(route_after_tools(data), "assistant")
        data["messages"].insert(0, AIMessage(content="Could you tell me what happened and where you're hurt?"))
        self.assertEqual(route_after_tools(data), "ask_missing_intake")
        data["messages"][1] = HumanMessage(content="actually no, it was my left leg")
        self.assertEqual(route_after_tools(data), "assistant")

    def test_actually_initial_accident_after_how_can_i_help(self):
        data = state("actually ମୋର ଗୋଟେ accident ହେଇଥିଲା ମୁଁ ତା ଉପରେ ଟିକେ କଥା ହେବାର ଥିଲା",
                     result="Saved. Injury details missing: ask what happened and where they are hurt.")
        data["intake_turns"] = 1
        data["messages"][1].tool_calls[0]["args"]["injury_details_needed"] = True
        data["messages"].insert(0, AIMessage(content="ଆଜି ମୁଁ ଆପଣଙ୍କୁ କିପରି ସାହାଯ୍ୟ କରିପାରିବି?"))
        self.assertEqual(route_after_tools(data), "ask_missing_intake")
        data["messages"][1] = HumanMessage(content="actually no, it was my left leg")
        self.assertEqual(route_after_tools(data), "assistant")

    def test_not_opted_in_or_not_routine(self):
        self.assertIsNone(fast_question_field(state(simple=False)))
        self.assertIsNone(fast_question_field(state(urgency="urgent")))

    def test_suggested_field_requires_saved_record_agreement(self):
        data = state()
        args = data["messages"][1].tool_calls[0]["args"]
        del args["simple_intake_update"]
        args["next_intake_field"] = "severity"
        with self.assertLogs("app.agent.intake.fast_questions", level="INFO") as logs:
            self.assertEqual(route_after_tools(data), "ask_missing_intake")
        self.assertIn("saved record verified, next field=severity", logs.output[0])
        args["next_intake_field"] = "prior_treatment"
        self.assertEqual(route_after_tools(data), "assistant")
        args["next_intake_field"] = "unknown"
        self.assertEqual(route_after_tools(data), "assistant")

    def test_suggestion_never_overrides_explicit_no_or_safety_checks(self):
        for text, urgency, simple in (
            ("It started two days ago", "routine", False),
            ("Actually no, it was my left leg", "routine", None),
            ("Can I speak to the doctor?", "routine", None),
            ("It started two days ago", "urgent", None),
        ):
            data = state(text, urgency=urgency, simple=simple)
            data["messages"][1].tool_calls[0]["args"]["next_intake_field"] = "severity"
            self.assertEqual(route_after_tools(data), "assistant", text)
        data = state(simple=None)
        data["messages"][1].tool_calls[0]["args"]["next_intake_field"] = "severity"
        data["urgency"] = "urgent"
        self.assertEqual(route_after_tools(data), "assistant")

    def test_suggested_injury_details_requires_success_and_matching_flag(self):
        data = state(simple=None,
                     result="Saved. Injury details missing: ask what happened and where they are hurt.")
        args = data["messages"][1].tool_calls[0]["args"]
        args.update(next_intake_field="injury_details", injury_details_needed=True)
        self.assertEqual(route_after_tools(data), "ask_missing_intake")
        args["injury_details_needed"] = False
        self.assertEqual(route_after_tools(data), "assistant")
        args["injury_details_needed"] = True
        data["messages"][-1].content = "The inquiry could NOT be saved."
        self.assertEqual(route_after_tools(data), "assistant")

    def test_unambiguous_saved_onset_answer_without_model_opt_in(self):
        data = state("ହେଇଗଲାଣି 1 ସପ୍ତାହ ତଳେ", simple=None)
        data["messages"].insert(0, AIMessage(content="ଏହି ଦୁର୍ଘଟଣା କେବେ ହୋଇଥିଲା?"))
        args = data["messages"][-2].tool_calls[0]["args"]
        args["started_when"] = "one week ago"
        self.assertEqual(route_after_tools(data), "ask_missing_intake")
        args["simple_intake_update"] = False
        self.assertEqual(route_after_tools(data), "assistant")
        args["simple_intake_update"] = None
        args["urgency"] = "urgent"
        self.assertEqual(route_after_tools(data), "assistant")
        args["urgency"] = "routine"
        data["messages"][1] = HumanMessage(content="1 ସପ୍ତାହ ତଳେ but my pain is worse")
        self.assertEqual(route_after_tools(data), "assistant")
        data["messages"][1] = HumanMessage(content="ହେଇଗଲାଣି 1 ସପ୍ତାହ ତଳେ")
        data["messages"][0] = AIMessage(content="Where are you hurt?")
        self.assertEqual(route_after_tools(data), "assistant")

    def test_additional_clear_onset_answer_without_losing_new_details(self):
        data = state("ଏଇଟା 3 ଦିନ ତଳେ ହେଇଥିଲା।", simple=None)
        data["messages"].insert(0, AIMessage(content="ଏହି ଦୁର୍ଘଟଣା କେବେ ହୋଇଥିଲା?"))
        args = data["messages"][-2].tool_calls[0]["args"]
        args["started_when"] = "three days ago"
        self.assertEqual(route_after_tools(data), "ask_missing_intake")
        data["messages"][1] = HumanMessage(content="ଏଇଟା 3 ଦିନ ତଳେ ହେଇଥିଲା କିନ୍ତୁ ବେଥା ବଢୁଛି")
        self.assertEqual(route_after_tools(data), "assistant")
        data["messages"][1] = HumanMessage(content="ଏଇଟା 3 ଦିନ ତଳେ ହେଇଥିଲା।")
        data["messages"][-1].content = "The inquiry could NOT be saved."
        self.assertEqual(route_after_tools(data), "assistant")

    def test_duration_fallback_saves_then_uses_one_llm(self):
        data = state("ହେଇଗଲାଣି 1 ସପ୍ତାହ ତଳେ", simple=None)
        args = data["messages"][1].tool_calls[0]["args"]
        args["started_when"] = "one week ago"
        llm = MagicMock()
        llm.bind_tools.return_value.invoke.return_value = data["messages"][1]
        set_reply_language("en")
        with patch("app.agent.intake.nodes.get_llm", return_value=llm), \
             patch("app.agent.intake.tools.upsert_inquiry", return_value=True) as save, \
             patch("app.agent.intake.tools._ensure_callback", return_value=True), \
             patch("app.agent.intake.tools._missing_intake", return_value=["severity", "prior_treatment"]):
            graph = build_graph(MemorySaver())
            result = graph.invoke(
                {"messages": [AIMessage(content="ଏହି ଦୁର୍ଘଟଣା କେବେ ହୋଇଥିଲା?"),
                              HumanMessage(content="ହେଇଗଲାଣି 1 ସପ୍ତାହ ତଳେ")],
                 "caller_type": "new", "identity_stage": "complete", "urgency": "routine"},
                {"configurable": {"thread_id": "duration-fast", "caller_phone": "test"}},
            )
        save.assert_called_once()
        self.assertEqual(llm.bind_tools.return_value.invoke.call_count, 1)
        self.assertEqual(result["messages"][-1].content, QUESTIONS["severity"]["en"])

    def test_accident_without_description_asks_what_and_where(self):
        data = state("I had an accident", result="Saved. Injury details missing: ask what happened and where they are hurt.")
        data["messages"][1].tool_calls[0]["args"]["injury_details_needed"] = True
        set_reply_language("en")
        self.assertEqual(route_after_tools(data), "ask_missing_intake")
        self.assertEqual(ask_missing_intake(data)["messages"][0].content, QUESTIONS["injury_details"]["en"])

    def test_tool_does_not_finish_intake_when_injury_details_missing(self):
        with patch("app.agent.intake.tools.upsert_inquiry", return_value=True), \
             patch("app.agent.intake.tools._ensure_callback", return_value=True), \
             patch("app.agent.intake.tools._missing_intake", return_value=[]):
            result = request_callback.func(
                condition="accident", urgency="routine",
                config={"configurable": {"thread_id": "t", "caller_phone": "test"}},
                injury_details_needed=True,
            )
        self.assertEqual(result, "Saved. Injury details missing: ask what happened and where they are hurt.")

    def test_failed_save_does_not_ask_fast_question(self):
        data = state("I had an accident", result="The inquiry could NOT be saved.")
        data["messages"][1].tool_calls[0]["args"]["injury_details_needed"] = True
        self.assertEqual(route_after_tools(data), "assistant")

    def test_failed_or_unrecognized_save_never_fast_paths(self):
        for result in ("The inquiry could NOT be saved.",
                       "The inquiry was saved, but the callback could NOT be saved.",
                       "Saved. Intake still missing: unknown."):
            self.assertEqual(route_after_tools(state(result=result)), "assistant")

    def test_multiple_tools_never_fast_path(self):
        extra = [{"name": "connect_to_assistant", "args": {"caller_agreed": True},
                  "id": "two", "type": "tool_call"}]
        self.assertEqual(route_after_tools(state(extra_calls=extra)), "assistant")

    def test_fixed_question_is_cacheable(self):
        self.assertIn(QUESTIONS["prior_treatment"]["or"], fixed_pieces())

    def test_full_graph_uses_one_llm_call_after_save(self):
        llm = MagicMock()
        llm.bind_tools.return_value.invoke.return_value = state()["messages"][1]
        set_reply_language("en")
        with patch("app.agent.intake.nodes.get_llm", return_value=llm), \
             patch("app.agent.intake.tools.upsert_inquiry", return_value=True), \
             patch("app.agent.intake.tools._ensure_callback", return_value=True), \
             patch("app.agent.intake.tools._missing_intake", return_value=["severity", "prior_treatment"]):
            graph = build_graph(MemorySaver())
            result = graph.invoke(
                {"messages": [HumanMessage(content="It started two days ago")],
                 "caller_type": "new", "identity_stage": "complete", "urgency": "routine"},
                {"configurable": {"thread_id": "fast-intake", "caller_phone": "test"}},
            )
        self.assertEqual(llm.bind_tools.return_value.invoke.call_count, 1)
        self.assertEqual(result["messages"][-1].content, QUESTIONS["severity"]["en"])

    def test_full_graph_uses_validated_suggestion_without_second_llm(self):
        data = state()
        args = data["messages"][1].tool_calls[0]["args"]
        del args["simple_intake_update"]
        args["next_intake_field"] = "severity"
        llm = MagicMock()
        llm.bind_tools.return_value.invoke.return_value = data["messages"][1]
        set_reply_language("en")
        with patch("app.agent.intake.nodes.get_llm", return_value=llm), \
             patch("app.agent.intake.tools.upsert_inquiry", return_value=True) as save, \
             patch("app.agent.intake.tools._ensure_callback", return_value=True), \
             patch("app.agent.intake.tools._missing_intake", return_value=["severity", "prior_treatment"]):
            graph = build_graph(MemorySaver())
            result = graph.invoke(
                {"messages": [HumanMessage(content="It started two days ago")],
                 "caller_type": "new", "identity_stage": "complete", "urgency": "routine"},
                {"configurable": {"thread_id": "suggested-intake", "caller_phone": "test"}},
            )
        save.assert_called_once()
        self.assertEqual(llm.bind_tools.return_value.invoke.call_count, 1)
        self.assertEqual(result["messages"][-1].content, QUESTIONS["severity"]["en"])


if __name__ == "__main__":
    unittest.main()
