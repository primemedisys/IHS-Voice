"""
app/services/inbound/call_logs.py
────────────────────────────
Saves call logs and callback requests.
A DB failure here is logged but never crashes the live call.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import select, update

from app.database import get_session
from app.models.call_logs import CallLog
from app.models.callback import Callback
from app.services.shared.callers import find_caller_id

logger = logging.getLogger(__name__)


# def start_call(call_id: str, phone: str, caller_id: int | None = None) -> None:
#     """Create the call_logs row when a call begins (caller_id = the person behind the phone number)."""
#     try:
#         with get_session() as db:
#             db.add(CallLog(call_id=call_id, caller_phone=phone, caller_id=caller_id))
#     except Exception:
#         logger.error("❌ [CallService] Could not log call start: %s", call_id)

def start_call(
    call_id: str,
    phone: str,
    caller_id: int | None = None,
    direction: str | None = None,
    appointment_id: int | None = None,
) -> None:
    """Create a call log; direction and appointment are optional."""
    try:
        with get_session() as db:
            db.add(CallLog(
                call_id=call_id,
                caller_phone=phone,
                caller_id=caller_id,
                direction=direction,
                appointment_id=appointment_id,
            ))
    except Exception:
        logger.error("❌ [CallService] Could not log call start: %s", call_id)


def end_call(call_id: str, caller_type: str | None, patient_id: int | None, urgency: str | None) -> None:
    """Fill in the final details of the call_logs row when the call ends."""
    try:
        with get_session() as db:
            log = db.scalar(select(CallLog).where(CallLog.call_id == call_id))
            if log:
                log.caller_type = caller_type
                log.patient_id = patient_id
                log.urgency = urgency
                log.ended_at = datetime.now(timezone.utc)
    except Exception:
        logger.error("❌ [CallService] Could not log call end: %s", call_id)


def mark_call_ended(call_id: str) -> None:
    """Close an unfinished log without overwriting its clinical or identity fields."""
    try:
        with get_session() as db:
            db.execute(update(CallLog).where(CallLog.call_id == call_id, CallLog.ended_at.is_(None))
                       .values(ended_at=datetime.now(timezone.utc)))
    except Exception:
        logger.exception("Could not mark call ended: %s", call_id)

def create_callback(
    call_id: str,
    phone: str,
    issue: str,
    urgency: str,
    name: str | None = None,
    date_of_birth: str | None = None,
    reason: str | None = None,
) -> bool:
    """Save a callback request for the doctor's team. Returns True if saved, False if it failed."""
    caller_id = find_caller_id(phone)   # link the task to the person (None if unknown)
    try:
        with get_session() as db:
            db.add(Callback(call_id=call_id, caller_id=caller_id, name=name, phone=phone, date_of_birth=date_of_birth, issue=issue, urgency=urgency, reason=reason))
        logger.info("✅ [CallService] Callback saved (%s) for call %s", urgency, call_id)
        return True
    except Exception:
        logger.error("❌ [CallService] Callback NOT saved for call %s", call_id)
        return False
