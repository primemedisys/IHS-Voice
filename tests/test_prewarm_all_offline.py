"""Prewarming and personalized greeting checks; no provider requests."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.speech import cache, factory
from app.speech.text_utils import APPROVED_GREETING_PARTS
from app.voice.session import CallSession
from app.agent.booking.nodes import _ANYTHING_CLARIFY, _CALLBACK_ASK
from app.agent.identity.nodes import _NEW_IDENTITY_LINES
from app.speech.text_utils import split_sentences


class PrewarmTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_static_variants_and_no_placeholder_audio(self):
        replies = {
            "greeting": {"en": "Welcome."},
            "other": {"en": ["A static reply.", "Another static reply."], "or": "ସ୍ୱାଗତ।"},
            "personal": {"en": "Hello {name}."},
        }
        generated = []

        async def synth(text):
            generated.append(text)
            return b"audio"

        with patch.object(factory, "load_replies", return_value=replies), \
             patch.object(factory.cache, "get", return_value=None), \
             patch.object(factory, "synthesize_ulaw", side_effect=synth):
            complete = await factory.prewarm_fixed_lines()
        self.assertTrue(complete)
        self.assertIn("A static reply.", generated)
        self.assertIn("Another static reply.", generated)
        self.assertIn("ସ୍ୱାଗତ।", generated)
        self.assertTrue(all("{" not in text for text in generated))
        self.assertIn(APPROVED_GREETING_PARTS["or"][0], generated)
        self.assertIn(_ANYTHING_CLARIFY["or"][3], generated)
        self.assertIn(_CALLBACK_ASK["or"], generated)
        self.assertIn(_NEW_IDENTITY_LINES["or"][1], generated)
        with patch.object(cache, "load_replies", return_value={}):
            cache.fixed_pieces.cache_clear()
            for line in _ANYTHING_CLARIFY["or"]:
                for piece in split_sentences(line):
                    self.assertTrue(cache.is_fixed(piece))
            self.assertTrue(cache.is_fixed(_NEW_IDENTITY_LINES["or"][1]))
            self.assertTrue(cache.is_fixed(_CALLBACK_ASK["or"]))
            self.assertFalse(cache.is_fixed(_NEW_IDENTITY_LINES["or"][0].format(name="Sam", age=24)))
            cache.fixed_pieces.cache_clear()

    async def test_approved_greeting_splits_without_caching_patient_name(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session.lang = "en"
        session.mode = "inbound"
        session._find_caller_by_phone = lambda: (1, "Test Patient")
        session._is_approved_caller = lambda _: True
        greeting = await session._greet_inbound()
        session._greet_inbound = AsyncMock(return_value=greeting)
        session._speak = AsyncMock(return_value="reply")
        session._wait_played = AsyncMock(return_value=True)
        with patch("app.voice.session.refresh_db_config"):
            await session._greet()
        parts = session._speak.await_args.kwargs["pieces_override"]
        self.assertEqual(" ".join(parts), greeting)
        with patch.object(cache, "load_replies", return_value={}):
            cache.fixed_pieces.cache_clear()
            self.assertTrue(cache.is_fixed(parts[0]))
            self.assertFalse(cache.is_fixed(parts[1]))
            cache.fixed_pieces.cache_clear()

    async def test_incomplete_greeting_closes_stream(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session._greet_inbound = AsyncMock(return_value="Hello")
        session._speak = AsyncMock(return_value=None)
        session._close_stream = AsyncMock()
        with patch("app.voice.session.refresh_db_config"):
            await session._greet()
        self.assertTrue(session._ending)
        session._close_stream.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
