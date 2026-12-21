"""
Safety guards for outbound calling. Offline: no database, no phone calls.
Run: python tests/test_outbound_safety_offline.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.services.outbound import scheduler  # noqa: E402

calls: list[str] = []


def _install_fakes():
    calls.clear()
    scheduler.appointment_service.housekeeping = lambda: calls.append("housekeeping")
    scheduler.appointment_service.claim_due = lambda limit: (calls.append(f"claim_due({limit})") or [])

    async def fake_place_call(appointment):
        calls.append("place_call")
        return True

    scheduler.outbound_service.place_call = fake_place_call


def _run():
    asyncio.run(scheduler.run_due_reminders())


def test_outbound_disabled_does_nothing_at_all():
    _install_fakes()
    old = settings.OUTBOUND_ENABLED
    settings.OUTBOUND_ENABLED = False
    try:
        scheduler._in_calling_hours = lambda: True          # even inside calling hours
        _run()
    finally:
        settings.OUTBOUND_ENABLED = old
    assert calls == [], calls


def test_outside_calling_hours_claims_nothing():
    _install_fakes()
    old = settings.OUTBOUND_ENABLED
    settings.OUTBOUND_ENABLED = True
    try:
        scheduler._in_calling_hours = lambda: False
        _run()
    finally:
        settings.OUTBOUND_ENABLED = old
    assert "claim_due" not in " ".join(calls) and "place_call" not in calls, calls


def test_inside_calling_hours_claims_at_most_the_configured_batch():
    _install_fakes()
    old = settings.OUTBOUND_ENABLED
    settings.OUTBOUND_ENABLED = True
    try:
        scheduler._in_calling_hours = lambda: True
        _run()
    finally:
        settings.OUTBOUND_ENABLED = old
    assert calls == ["housekeeping", f"claim_due({settings.OUTBOUND_MAX_PER_RUN})"], calls


def test_each_claimed_appointment_gets_exactly_one_call():
    _install_fakes()
    scheduler.appointment_service.claim_due = lambda limit: [{"id": 1}, {"id": 2}]
    real_sleep = asyncio.sleep

    async def no_wait(_seconds):
        await real_sleep(0)

    scheduler.asyncio.sleep = no_wait
    old = settings.OUTBOUND_ENABLED
    settings.OUTBOUND_ENABLED = True
    try:
        scheduler._in_calling_hours = lambda: True
        _run()
    finally:
        settings.OUTBOUND_ENABLED = old
        scheduler.asyncio.sleep = real_sleep
    assert calls.count("place_call") == 2, calls


def test_a_failing_pass_never_crashes_the_scheduler():
    _install_fakes()

    def boom():
        raise RuntimeError("db down")

    scheduler.appointment_service.housekeeping = boom
    old = settings.OUTBOUND_ENABLED
    settings.OUTBOUND_ENABLED = True
    try:
        scheduler._in_calling_hours = lambda: True
        _run()                         # must not raise
    finally:
        settings.OUTBOUND_ENABLED = old


def test_outbound_logs_do_not_contain_patient_names():
    text = (Path(__file__).resolve().parents[1] / "app" / "voice" / "session.py").read_text(encoding="utf-8")
    assert "Reminder call for %s" not in text
    assert "_confirm_reminder_playback" not in text and "_finish_outbound_reminder" not in text   # dead code is gone


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
