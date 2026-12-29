"""Focused Plan A checks; no network, database, or real patient data."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.routes.v1 import staff
from app.speech import factory
from app.speech.audio_utils import VoiceActivityDetector
from app.speech.sarvam import client
from app.voice.session import CallSession


class SpeechCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_fixed_requests_synthesize_once(self):
        saved = {}
        started = asyncio.Event()
        release = asyncio.Event()

        async def make(text, lang):
            started.set()
            await release.wait()
            return b"audio"

        def get(*key):
            return saved.get(key)

        def put(*args):
            saved[args[:-1]] = args[-1]

        factory._fixed_locks.clear()
        with patch.object(factory.cache, "is_fixed", return_value=True), \
             patch.object(factory.cache, "get", side_effect=get), \
             patch.object(factory.cache, "put", side_effect=put), \
             patch.object(factory, "_make_speech", new_callable=AsyncMock, side_effect=make) as synth:
            first = asyncio.create_task(factory.synthesize_ulaw("fixed", "en"))
            await started.wait()
            second = asyncio.create_task(factory.synthesize_ulaw("fixed", "en"))
            await asyncio.sleep(0)
            release.set()
            self.assertEqual(await asyncio.gather(first, second), [b"audio", b"audio"])
            self.assertEqual(synth.await_count, 1)
        factory._fixed_locks.clear()

    async def test_dynamic_speech_is_not_cached(self):
        with patch.object(factory.cache, "is_fixed", return_value=False), \
             patch.object(factory.cache, "put") as put, \
             patch.object(factory, "_make_speech", new_callable=AsyncMock, return_value=b"audio"):
            await factory.synthesize_ulaw("patient specific", "en")
            put.assert_not_called()

    async def test_cache_key_includes_provider_voice_language_and_text(self):
        key = factory.cache._name("sarvam", "speaker", "en", "hello")
        for args in (("bodhan", "speaker", "en", "hello"),
                     ("sarvam", "other", "en", "hello"),
                     ("sarvam", "speaker", "hi", "hello"),
                     ("sarvam", "speaker", "en", "goodbye")):
            self.assertNotEqual(key, factory.cache._name(*args))

    async def test_sarvam_http_retries_once(self):
        limited = SimpleNamespace(status_code=429, headers={"retry-after": "0"})
        ok = SimpleNamespace(status_code=200)
        http = SimpleNamespace(post=AsyncMock(side_effect=[limited, ok]))
        with patch.object(client, "get_client", return_value=http), \
             patch.object(client.asyncio, "sleep", new_callable=AsyncMock):
            self.assertIs(await client.post("/text-to-speech", json={}), ok)
        self.assertEqual(http.post.await_count, 2)

    async def test_dashboard_update_and_rollback_wake_prewarm(self):
        with patch.object(staff.bot_config, "save_config", return_value={"ok": True}), \
             patch.object(staff.bot_config, "rollback_config", return_value={"ok": True}), \
             patch.object(staff, "invalidate"), \
             patch.object(factory, "request_fixed_prewarm") as wake:
            await staff.save_bot_config("fixed_replies", staff.ConfigUpdate(value={}, updated_by="test"))
            await staff.rollback_bot_config("fixed_replies", staff.RollbackBody(version=1))
            self.assertEqual(wake.call_count, 2)
            await staff.save_bot_config("doctor_answers", staff.ConfigUpdate(value={}, updated_by="test"))
            self.assertEqual(wake.call_count, 2)

    async def test_wakeup_event_is_signalled(self):
        event = asyncio.Event()
        with patch.object(factory, "_prewarm_wakeup", event):
            factory.request_fixed_prewarm()
            self.assertTrue(event.is_set())


class VadTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_speech_captured_only_at_new_identity_confirmation(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session.vad = VoiceActivityDetector(100, 600, 300, 10000)
        event = SimpleNamespace(audio=b"x")
        voice = (1000).to_bytes(2, "little", signed=True) * 160
        silence = b"\0" * 320
        async def say_short():
            with patch("app.voice.session.ulaw_to_pcm", return_value=voice):
                for _ in range(9):
                    await session._on_media(event)
            with patch("app.voice.session.ulaw_to_pcm", return_value=silence):
                for _ in range(30):
                    await session._on_media(event)
        session._last_inbound_state = {"identity_stage": "new_age"}
        await say_short()
        self.assertTrue(session.turns.empty())
        session._last_inbound_state = {"identity_stage": "new_confirm_age"}
        await say_short()
        self.assertFalse(session.turns.empty())

    async def test_interruption_preserves_utterance_and_greeting_protection(self):
        session = CallSession(SimpleNamespace(), None, None, SimpleNamespace())
        session.vad = VoiceActivityDetector(100, 600, 100, 10000)
        session.speaking = True
        session._barge_in = AsyncMock(side_effect=lambda: setattr(session, "speaking", False))
        event = SimpleNamespace(audio=b"x")
        voice = (1000).to_bytes(2, "little", signed=True) * 160
        silence = b"\0" * 320
        with patch("app.voice.session.ulaw_to_pcm", return_value=voice):
            session.greeting_active = True
            await session._on_media(event)
            session._barge_in.assert_not_awaited()
            session.greeting_active = False
            for _ in range(20):
                await session._on_media(event)
        session._barge_in.assert_awaited_once()
        with patch("app.voice.session.ulaw_to_pcm", return_value=silence):
            for _ in range(30):
                await session._on_media(event)
        self.assertFalse(session.turns.empty())
        self.assertEqual(session.vad.last_end_silence_ms, 600)


if __name__ == "__main__":
    unittest.main()
