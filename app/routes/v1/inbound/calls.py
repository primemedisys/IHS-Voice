"""Inbound call logs: list calls, read a transcript and its summary."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.database import get_session
from app.models.call_logs import CallLog
from app.models.call_message import CallMessage
from app.models.call_summary import CallSummary
from app.routes.v1.appointments import _require_key
from app.services.shared.patients import normalize_phone

router = APIRouter(prefix="/inbound/calls", tags=["inbound-calls"], dependencies=[Depends(_require_key)])


def _log_row(call: CallLog) -> dict:
    return {
        "call_id": call.call_id,
        "phone": call.caller_phone,
        "caller_id": call.caller_id,
        "patient_id": call.patient_id,
        "caller_type": call.caller_type,
        "urgency": call.urgency,
        "direction": call.direction,
        "appointment_id": call.appointment_id,
        "recording_url": call.recording_url,
        "ended_reason": call.ended_reason,
        "started_at": call.started_at.isoformat() if call.started_at else None,
        "ended_at": call.ended_at.isoformat() if call.ended_at else None,
    }


@router.get("")
def list_inbound_calls(phone: str | None = None, limit: int = 100) -> list[dict]:
    with get_session() as db:
        query = select(CallLog).where(CallLog.direction == "inbound").order_by(CallLog.started_at.desc())
        if phone:
            query = query.where(CallLog.caller_phone == normalize_phone(phone))
        return [_log_row(c) for c in db.scalars(query.limit(max(1, min(limit, 500))))]


@router.get("/{call_id}")
def get_inbound_call(call_id: str) -> dict:
    with get_session() as db:
        call = db.scalar(select(CallLog).where(CallLog.call_id == call_id))
        if not call:
            raise HTTPException(status_code=404, detail="Call not found.")

        messages = db.scalars(
            select(CallMessage).where(CallMessage.call_id == call_id).order_by(CallMessage.seq)
        )
        summary = db.scalar(select(CallSummary).where(CallSummary.call_id == call_id))

        return {
            **_log_row(call),
            "messages": [
                {
                    "seq": m.seq,
                    "role": m.role,
                    "text": m.text,
                    "text_en": m.text_en,
                    "language": m.language,
                }
                for m in messages
            ],
            "summary": summary.summary if summary else None,
        }
