"""
app/speech/factory.py
─────────────────────
The rest of the app calls ONLY this file for speech:
  transcribe(wav)              -> Transcript(text, language)
  synthesize_ulaw(text, lang)  -> 8 kHz mu-law audio, with the disk cache for fixed lines
  prewarm_fixed_lines()        -> makes the common spoken lines once, in Odia, Hindi, English order
STT_PROVIDER / TTS_PROVIDER in .env choose Sarvam or Bodhan.
"""

import asyncio
import json
import logging
import re
import time

from app.agent.shared.loader import iter_variants, load_replies
from app.config import settings
from app.speech import cache
from app.speech.base import QuotaError, SpeechError, Transcript
from app.speech.text_utils import APPROVED_GREETING_PARTS, detect_language, split_sentences

# Speech provider imports
from app.speech.sarvam import sarvam_stt, sarvam_tts
from app.speech.sarvam.client import close_client
from app.speech.bodhan import bodhan_stt, bodhan_tts
from app.speech.bodhan.client import close_http_client


logger = logging.getLogger("voice.speech")

# ==================================================
# SETTINGS
# ==================================================

# Lines made once at startup so they play instantly during calls
PREWARM_KEYS = (
    "greeting",
    "filler_empathy",
    "filler_details",
    "filler_question",
    "emergency_transfer",
    "not_understood",
    "ask_identity",
    "new_ask_name",
    "new_ask_age",
    "confirm_age",
)

# semaphore for limiting concurrent TTS requests (Sarvam or Bodhan)
_semaphore: asyncio.Semaphore | None = None
_fixed_locks: dict[str, asyncio.Lock] = {}
_prewarm_wakeup: asyncio.Event | None = None


# ==================================================
# SPEECH PROVIDER SETUP
# ==================================================

def _limit() -> asyncio.Semaphore:
    """At most TTS_CONCURRENCY speech requests at the same time."""
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(settings.TTS_CONCURRENCY)
    return _semaphore


def _voice_id() -> str:
    """Everything that changes the sound, used in the cache file name."""
    if settings.TTS_PROVIDER.lower() == "sarvam":
        return (f"{settings.SARVAM_TTS_MODEL}:{settings.SARVAM_TTS_SPEAKER}:"
                f"{settings.SARVAM_TTS_PACE}:{settings.SARVAM_TTS_TEMPERATURE}")
    return f"{settings.BODHAN_VOICE}:{settings.BODHAN_TTS_STYLE}"


def missing_speech_settings() -> list[str]:
    """Names of empty settings for the chosen speech providers."""
    stt, tts = settings.STT_PROVIDER.lower(), settings.TTS_PROVIDER.lower()
    missing: list[str] = []

    if "sarvam" in (stt, tts) and not settings.SARVAM_API_KEY:
        missing.append("SARVAM_API_KEY")

    if tts == "sarvam" and not settings.SARVAM_TTS_SPEAKER:
        missing.append("SARVAM_TTS_SPEAKER")

    if stt == "bodhan" and not settings.stt_api_key:
        missing.append("BODHAN_TRANSCRIBE_API_KEY")

    if tts == "bodhan" and not (settings.tts_api_key and settings.BODHAN_VOICE):
        missing.append("BODHAN_SPEAK_API_KEY / BODHAN_VOICE")

    return missing


# ==================================================
# SPEECH TO TEXT
# ==================================================

async def transcribe(wav_bytes: bytes) -> Transcript:
    """Speech to text with the chosen provider."""
    started = time.perf_counter()
    try:
        if settings.STT_PROVIDER.lower() == "sarvam":
            return await sarvam_stt.transcribe(wav_bytes)
        return Transcript(
            text=await bodhan_stt.transcribe(wav_bytes),
            language=None,
        )
    finally:
        logger.info("⏱️ [Speech] STT provider=%s operation %.2fs",
                    settings.STT_PROVIDER.lower(), time.perf_counter() - started)


# ==================================================
# TEXT TO SPEECH
# ==================================================

async def _make_speech(text: str, lang: str) -> bytes:
    """Ask the chosen provider to speak (no cache)."""
    started = time.perf_counter()
    try:
        if settings.TTS_PROVIDER.lower() == "sarvam":
            return await sarvam_tts.synthesize_ulaw(text, lang)
        return await bodhan_tts.synthesize_ulaw(text, lang)
    finally:
        logger.info("⏱️ [Speech] TTS provider=%s operation %.2fs",
                    settings.TTS_PROVIDER.lower(), time.perf_counter() - started)


async def synthesize_ulaw(
    text: str,
    lang: str | None = None,
    *,
    cache_allowed: bool = True,
) -> bytes:
    """Text to 8 kHz mu-law audio. Fixed lines come from the cache when they exist."""
    lang = lang or detect_language(text)
    provider, voice = settings.TTS_PROVIDER.lower(), _voice_id()

    fixed = cache_allowed and cache.is_fixed(text)

    if fixed:
        saved = cache.get(provider, voice, lang, text)
        if saved:
            return saved

    if not fixed:
        async with _limit():
            return await _make_speech(text, lang)

    # A prewarm and a call can request the same fixed piece simultaneously.
    # Recheck after taking the lock so only the first requester synthesizes it.
    key = cache._name(provider, voice, lang, text)
    lock = _fixed_locks.setdefault(key, asyncio.Lock())
    async with lock:
        saved = cache.get(provider, voice, lang, text)
        if saved:
            return saved
        async with _limit():
            ulaw = await _make_speech(text, lang)
        cache.put(provider, voice, lang, text, ulaw)
        return ulaw


# ==================================================
# PREWARM AT STARTUP
# ==================================================

def _variants_for(value, lang: str) -> list[str]:
    """The text variants of one fixed reply for one language (plain lists count as English)."""
    if isinstance(value, dict):
        return list(iter_variants(value.get(lang) or []))
    return list(iter_variants(value)) if lang == "en" else []


async def prewarm_fixed_lines() -> bool:
    """Cache static fixed speech, prioritizing the common lines and greetings."""
    try:
        replies = load_replies()
        from app.agent.intake.fast_questions import QUESTIONS
        from app.agent.booking.nodes import _ANYTHING_CLARIFY, _CALLBACK_ASK, _TRANSFER_UNCERTAIN_LINES
        from app.agent.identity.nodes import _NEW_IDENTITY_LINES

        order = [settings.DEFAULT_LANGUAGE] + [
            c for c in ("or", "hi", "en")
            if c != settings.DEFAULT_LANGUAGE
        ]

        todo: list[str] = [APPROVED_GREETING_PARTS[lang][0] for lang in order if lang in APPROVED_GREETING_PARTS]
        todo.extend(variants[lang] for lang in order for variants in QUESTIONS.values() if lang in variants)
        todo.extend(piece for lang in order for line in _ANYTHING_CLARIFY.get(lang, ())
                    for piece in split_sentences(line))
        todo.extend(piece for lang in order if lang in _CALLBACK_ASK
                    for piece in split_sentences(_CALLBACK_ASK[lang]))
        todo.extend(piece for lang in order if lang in _TRANSFER_UNCERTAIN_LINES
                    for piece in split_sentences(_TRANSFER_UNCERTAIN_LINES[lang]))
        todo.extend(piece for lang in order for line in _NEW_IDENTITY_LINES.get(lang, ())[1:]
                    for piece in split_sentences(line))

        for lang in order:
            keys = list(PREWARM_KEYS) + [key for key in replies if key not in PREWARM_KEYS]
            for key in keys:
                for text in _variants_for(replies.get(key), lang):
                    # Never synthesize a template with unfilled patient-specific fields.
                    todo.extend(piece for piece in split_sentences(text) if not re.search(r"\{[^{}]*\}", piece))

        todo = list(dict.fromkeys(todo))

        provider, voice = settings.TTS_PROVIDER.lower(), _voice_id()
        made = already = failures = 0

        for piece in todo:
            if cache.get(provider, voice, detect_language(piece), piece):
                already += 1
                continue

            try:
                await synthesize_ulaw(piece)
                made += 1
                failures = 0

            except (QuotaError, SpeechError) as e:
                failures += 1
                logger.warning("⚠️ [TTS] Prewarm problem: %s", e)

                if isinstance(e, QuotaError) or failures >= 3:
                    logger.warning("⚠️ [TTS] Prewarm stopped (budget, limit or errors). Calls still work for cached lines.")
                    break

        logger.info("[TTS] Prewarm: %s new, %s already saved, %s of %s pieces ready",
                    made, already, made + already, len(todo))
        return made + already == len(todo)
    except Exception:
        logger.exception("⚠️ [TTS] Pre-generation failed")
        return False


def request_fixed_prewarm() -> None:
    """Wake the local prewarm worker after a fixed-reply edit."""
    if _prewarm_wakeup is not None:
        _prewarm_wakeup.set()


async def maintain_fixed_prewarm() -> None:
    """Prewarm at startup and after configuration changes, without blocking calls."""
    from app.agent.shared.loader import refresh_db_config

    global _prewarm_wakeup
    wakeup = _prewarm_wakeup = asyncio.Event()
    last = None
    try:
        while True:
            wakeup.clear()
            retry = False
            try:
                await asyncio.to_thread(refresh_db_config)
                replies = await asyncio.to_thread(load_replies)
                fingerprint = json.dumps(replies, ensure_ascii=False, sort_keys=True)
                if fingerprint != last:
                    if await prewarm_fixed_lines():
                        last = fingerprint
                    else:
                        retry = True
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[TTS] Could not check fixed replies for prewarming")
            try:
                await asyncio.wait_for(
                    wakeup.wait(), timeout=max(300 if retry else 5, settings.BOT_CONFIG_TTL_SECONDS)
                )
            except asyncio.TimeoutError:
                pass
    finally:
        if _prewarm_wakeup is wakeup:
            _prewarm_wakeup = None


# ==================================================
# SHUTDOWN
# ==================================================

async def close_speech_clients() -> None:
    """Close HTTP clients on shutdown."""
    try:
        await close_client()
    except Exception:
        logger.warning("⚠️ [Speech] Could not close the Sarvam client cleanly", exc_info=True)

    try:
        await close_http_client()
    except Exception:
        logger.warning("⚠️ [Speech] Could not close the Bodhan client cleanly", exc_info=True)
