"""Focused checks for verified caller continuity and public address handling."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from app.agent import graph as inbound_graph
from app.agent.shared.clinic_questions import is_clinic_address_only
from app.voice.session import CallSession


class PublicQuestionTests(unittest.TestCase):
    def test_only_complete_address_question_uses_fast_path(self):
        for text in (
            "What is the clinic address?",
            "ହଁ, ମତେ ଟିକେ clinic address-ଟା କହିଥାନ୍ତେ।",
        ):
            self.assertTrue(is_clinic_address_only(text), text)
        for text in (
            "What is the clinic address and my appointment?",
            "What is the clinic address? My hand is hurting.",
            "Where is my appointment?",
        ):
            self.assertFalse(is_clinic_address_only(text), text)

    def test_public_address_does_not_call_model_or_callback(self):
        graph = inbound_graph.build_graph(MemorySaver())
        with patch.object(inbound_graph, "load_clinic", return_value={"address": "Test clinic address"}), \
             patch.object(inbound_graph, "current_language", return_value="en"), \
             patch("app.agent.intake.nodes.get_llm") as llm, \
             patch("app.agent.intake.tools.upsert_inquiry") as save:
            result = graph.invoke(
                {"messages": [HumanMessage(content="What is the clinic address?")],
                 "caller_type": "existing", "approved_phone_match": True,
                 "is_verified": False, "urgency": "routine"},
                {"configurable": {"thread_id": "public-address", "caller_phone": "test"}},
            )
        self.assertIn("Test clinic address", result["messages"][-1].content)
        llm.assert_not_called()
        save.assert_not_called()

    def test_hello_uses_fixed_language_reply(self):
        graph = inbound_graph.build_graph(MemorySaver())
        with patch.object(inbound_graph, "pick_reply", return_value="How can I help?"), \
             patch("app.agent.intake.nodes.get_llm") as llm:
            result = graph.invoke(
                {"messages": [HumanMessage(content="Hello.")], "caller_type": "existing",
                 "approved_phone_match": True, "is_verified": True, "urgency": "routine"},
                {"configurable": {"thread_id": "hello-again", "caller_phone": "test"}},
            )
        self.assertEqual(result["messages"][-1].content, "How can I help?")
        llm.assert_not_called()

    def test_logged_closing_phrase_does_not_discard_extra_question(self):
        phrase = ("\u0a28\u0a39\u0a40\u0a02 \u0a28\u0a39\u0a40\u0a02, "
                  "\u0a2c\u0a38 \u0a20\u0a40\u0a15 \u0a32\u0a3e\u0964")
        self.assertTrue(inbound_graph._is_call_closing(phrase))
        self.assertFalse(inbound_graph._is_call_closing(phrase + " what is the address?"))


class VerifiedAudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_prebuffer_only_activates_on_verification_transition(self):
        result = {"is_verified": True, "messages": [AIMessage(content="Verified.")]}
        graph = SimpleNamespace(invoke=MagicMock(return_value=result))
        session = CallSession(SimpleNamespace(), graph, None, SimpleNamespace())
        session.call_id = "test"
        session._last_inbound_state = {"is_verified": False}
        with patch("app.voice.session.save_snapshot"):
            await session._run_agent("yes", 0)
            self.assertTrue(session._just_verified)
            await session._run_agent("another turn", 0)
            self.assertFalse(session._just_verified)

    async def test_prebuffer_waits_for_both_pieces_before_sending(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session._send_audio = AsyncMock()
        session._send_marker = AsyncMock(return_value="marker")
        session._log_message = MagicMock()
        pending = asyncio.Event()
        release = asyncio.Event()

        async def synth(piece):
            if piece.startswith("Thank"):
                return b"first"
            pending.set()
            await release.wait()
            return b"second"

        with patch("app.voice.session.synthesize_ulaw", side_effect=synth):
            task = asyncio.create_task(
                session._speak("Thank you, Test. Your appointment is tomorrow.", 0, prebuffer=True)
            )
            await asyncio.wait_for(pending.wait(), 2)
            session._send_audio.assert_not_awaited()
            release.set()
            self.assertEqual(await task, "marker")
        self.assertEqual([call.args[0] for call in session._send_audio.await_args_list],
                         [b"first", b"second"])

    async def test_interruption_generation_prevents_prebuffered_audio(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session._send_audio = AsyncMock()
        pending = asyncio.Event()
        release = asyncio.Event()

        async def synth(piece):
            if piece.startswith("Thank"):
                return b"first"
            pending.set()
            await release.wait()
            return b"second"

        with patch("app.voice.session.synthesize_ulaw", side_effect=synth):
            task = asyncio.create_task(
                session._speak("Thank you, Test. Your appointment is tomorrow.", 0, prebuffer=True)
            )
            await asyncio.wait_for(pending.wait(), 2)
            session._generation += 1
            release.set()
            self.assertIsNone(await task)
        session._send_audio.assert_not_awaited()

    async def test_prebuffer_failure_does_not_play_partial_reply(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session._send_audio = AsyncMock()

        async def synth(piece):
            if piece.startswith("Thank"):
                return b"first"
            raise RuntimeError("provider unavailable")

        with patch("app.voice.session.synthesize_ulaw", side_effect=synth), \
             self.assertLogs("voice.session", level="ERROR"):
            marker = await session._speak(
                "Thank you, Test. Your appointment is tomorrow.", 0, prebuffer=True
            )
        self.assertIsNone(marker)
        session._send_audio.assert_not_awaited()

    async def test_just_verified_reply_requests_prebuffering(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session._just_verified = True
        session._speak = AsyncMock(return_value="marker")
        with patch("app.voice.session.settings.LOG_TRANSCRIPTS", False):
            await session._say_reply({"messages": [AIMessage(content="A verified response.")]}, 0)
        self.assertTrue(session._speak.await_args.kwargs["prebuffer"])

    async def test_verified_prebuffer_failure_uses_approved_fallback(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session._just_verified = True
        session._speak = AsyncMock(side_effect=[None, "fallback-marker"])
        with patch("app.voice.session.pick_reply", return_value="Please try again."), \
             patch("app.voice.session.settings.LOG_TRANSCRIPTS", False):
            reply, marker = await session._say_reply(
                {"messages": [AIMessage(content="Verified details.")]}, 0
            )
        self.assertEqual((reply, marker), ("Please try again.", "fallback-marker"))
        self.assertEqual(session._speak.await_count, 2)

    async def test_interrupted_verified_reply_does_not_play_fallback(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session._just_verified = True

        async def interrupted(*args, **kwargs):
            session._generation += 1
            return None

        session._speak = AsyncMock(side_effect=interrupted)
        with patch("app.voice.session.settings.LOG_TRANSCRIPTS", False):
            _, marker = await session._say_reply(
                {"messages": [AIMessage(content="Verified details.")]}, 0
            )
        self.assertIsNone(marker)
        session._speak.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
