"""Outbound call history and summaries for a reminder appointment."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.database import get_session
from app.models.appointment import Appointment
from app.models.call_logs import CallLog
from app.models.call_summary import CallSummary
from app.routes.v1.appointments import _require_key

router = APIRouter(prefix="/outbound/calls", tags=["outbound-calls"], dependencies=[Depends(_require_key)])


def _log_row(call: CallLog) -> dict:
    return {
        "call_id": call.call_id,
        "phone": call.caller_phone,
        "appointment_id": call.appointment_id,
        "recording_url": call.recording_url,
        "ended_reason": call.ended_reason,
        "started_at": call.started_at.isoformat() if call.started_at else None,
        "ended_at": call.ended_at.isoformat() if call.ended_at else None,
    }


@router.get("")
def list_outbound_calls(appointment_id: int | None = None, limit: int = 100) -> list[dict]:
    with get_session() as db:
        query = select(CallLog).where(CallLog.direction == "outbound").order_by(CallLog.started_at.desc())
        if appointment_id is not None:
            query = query.where(CallLog.appointment_id == appointment_id)
        return [_log_row(c) for c in db.scalars(query.limit(max(1, min(limit, 500))))]


@router.get("/{call_id}")
def get_outbound_call(call_id: str) -> dict:
    with get_session() as db:
        call = db.scalar(select(CallLog).where(CallLog.call_id == call_id))
        if not call:
            raise HTTPException(status_code=404, detail="Call not found.")
        summary = db.scalar(select(CallSummary).where(CallSummary.call_id == call_id))
        appointment = (
            db.scalar(select(Appointment).where(Appointment.id == call.appointment_id))
            if call.appointment_id else None
        )
        return {
            **_log_row(call),
            "summary": summary.summary if summary else None,
            "appointment_status": appointment.status if appointment else None,
            "appointment_outcome": appointment.outcome if appointment else None,
        }
