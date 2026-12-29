"""Do not speak or execute serialized tool-call text."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from app.agent.booking import nodes as booking
from app.agent.graph import build_graph, route_after_assistant
from app.agent.intake import nodes as intake
from app.agent.shared.safe_response import contains_internal_output
from app.voice.session import CallSession


LEAK = ('to=functions.request_callback  <tool_call>\n'
        '{"condition":"caller requested address","urgency":"routine"}\n'
        'The clinic is in Bhubaneswar.')


class InternalOutputTests(unittest.TestCase):
    def test_detects_serialized_tool_text_and_json(self):
        for value in (
            LEAK, '{"tool_calls": [{"name": "request_callback"}]}',
            'Intro {"condition":"test","urgency":"routine"}',
            '<tool_call>{"condition":"test"', '"next_intake_field": "severity"',
        ):
            self.assertTrue(contains_internal_output(value))

    def test_normal_clinic_address_is_allowed(self):
        self.assertFalse(contains_internal_output("The clinic is in Baramunda, Bhubaneswar."))
        self.assertFalse(contains_internal_output("କ୍ଲିନିକ୍ ଭୁବନେଶ୍ୱରରେ ଅଛି।"))

    def test_fake_tool_request_is_not_executed_or_exposed(self):
        llm = MagicMock()
        llm.bind_tools.return_value.invoke.return_value = AIMessage(content=LEAK)
        with patch.object(intake, "get_llm", return_value=llm), \
             patch.object(intake, "build_system_prompt", return_value="safe prompt"), \
             patch.object(intake, "pick_reply", return_value="Please try again."), \
             patch("app.agent.graph.is_clinic_address_only", return_value=False), \
             patch("app.agent.intake.tools.upsert_inquiry") as save:
            graph = build_graph(MemorySaver())
            with self.assertLogs("app.agent.intake.nodes", level="INFO") as logs:
                result = graph.invoke(
                    {"messages": [HumanMessage(content="What is the clinic address?")],
                     "caller_type": "new", "identity_stage": "complete", "urgency": "routine"},
                    {"configurable": {"thread_id": "fake-tool", "caller_phone": "test"}},
                )
        self.assertEqual(result["messages"][-1].content, "Please try again.")
        self.assertNotIn("request_callback", "\n".join(logs.output))
        self.assertNotIn("caller requested address", "\n".join(logs.output))
        save.assert_not_called()

    def test_real_structured_tool_call_is_preserved(self):
        llm = MagicMock()
        msg = AIMessage(content=LEAK, tool_calls=[
            {"name": "request_callback", "args": {"condition": "pain", "urgency": "routine"},
             "id": "call-one", "type": "tool_call"},
        ])
        llm.bind_tools.return_value.invoke.return_value = msg
        with patch.object(intake, "get_llm", return_value=llm), \
             patch.object(intake, "build_system_prompt", return_value="safe prompt"):
            result = intake.assistant({"messages": [HumanMessage(content="My leg hurts")]}, {})
        safe = result["messages"][0]
        self.assertEqual(safe.content, "")
        self.assertEqual(safe.tool_calls, msg.tool_calls)
        self.assertEqual(route_after_assistant({"messages": [safe]}), "tools")

    def test_booking_clinic_answer_blocks_fake_tool_text(self):
        client = MagicMock()
        client.invoke.return_value = AIMessage(content=LEAK)
        with patch("app.agent.llm.get_llm", return_value=client), \
             patch.object(booking, "build_system_prompt", return_value="safe prompt"), \
             patch.object(booking, "pick_reply", return_value="Please repeat."):
            result = booking.answer_question({"messages": [HumanMessage(content="Where is the clinic?")]})
        self.assertEqual(result, "Please repeat.")

    def test_booking_normal_clinic_answer_is_unchanged(self):
        client = MagicMock()
        client.invoke.return_value = AIMessage(content="The clinic is in Bhubaneswar.")
        with patch("app.agent.llm.get_llm", return_value=client), \
             patch.object(booking, "build_system_prompt", return_value="safe prompt"):
            result = booking.answer_question({"messages": [HumanMessage(content="Where is the clinic?")]})
        self.assertEqual(result, "The clinic is in Bhubaneswar.")


class VoiceOutputTests(unittest.IsolatedAsyncioTestCase):
    async def test_internal_text_never_reaches_bot_log_or_tts(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session._speak = AsyncMock(return_value="marker")
        with patch("app.voice.session.pick_reply", return_value="Please try again."), \
             patch("app.voice.session.settings.LOG_TRANSCRIPTS", True), \
             self.assertLogs("voice.session", level="INFO") as logs:
            reply, marker = await session._say_reply({"messages": [AIMessage(content=LEAK)]}, 0)
        self.assertEqual((reply, marker), ("Please try again.", "marker"))
        self.assertEqual(session._speak.await_args.args[0], "Please try again.")
        self.assertNotIn("request_callback", "\n".join(logs.output))
        self.assertNotIn("caller requested address", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
