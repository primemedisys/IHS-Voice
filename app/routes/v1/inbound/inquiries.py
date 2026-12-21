"""Inbound inquiries captured during a call (what the caller wanted)."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.database import get_session
from app.models.inbound_inquiry import InboundInquiry
from app.routes.v1.appointments import _require_key
from app.services.shared.patients import normalize_phone

router = APIRouter(prefix="/inbound/inquiries", tags=["inbound-inquiries"], dependencies=[Depends(_require_key)])

OUTCOMES = {"open", "completed", "transferred", "abandoned"}


class OutcomeUpdate(BaseModel):
    outcome: str


def _row(i: InboundInquiry) -> dict:
    return {
        "call_id": i.call_id,
        "phone": i.phone,
        "name": i.name,
        "patient_id": i.patient_id,
        "caller_id": i.caller_id,
        "patient_type": i.patient_type,
        "identity_status": i.identity_status,
        "condition": i.condition,
        "symptoms": i.symptoms,
        "wants_appointment": i.wants_appointment,
        "wants_receptionist": i.wants_receptionist,
        "preferred_date": i.preferred_date.isoformat() if i.preferred_date else None,
        "preferred_time": i.preferred_time,
        "preferred_slot_text": i.preferred_slot_text,
        "outcome": i.outcome,
        "summary": i.summary,
        "call_started_at": i.call_started_at.isoformat() if i.call_started_at else None,
        "call_ended_at": i.call_ended_at.isoformat() if i.call_ended_at else None,
    }


@router.get("")
def list_inquiries(phone: str | None = None, outcome: str | None = None, limit: int = 100) -> list[dict]:
    with get_session() as db:
        query = select(InboundInquiry).order_by(InboundInquiry.call_started_at.desc())
        if phone:
            query = query.where(InboundInquiry.phone == normalize_phone(phone))
        if outcome:
            query = query.where(InboundInquiry.outcome == outcome)
        return [_row(i) for i in db.scalars(query.limit(max(1, min(limit, 500))))]


@router.get("/{call_id}")
def get_inquiry(call_id: str) -> dict:
    with get_session() as db:
        inquiry = db.scalar(select(InboundInquiry).where(InboundInquiry.call_id == call_id))
        if not inquiry:
            raise HTTPException(status_code=404, detail="Inquiry not found.")
        return _row(inquiry)


@router.post("/{call_id}/outcome")
def update_inquiry_outcome(call_id: str, body: OutcomeUpdate) -> dict:
    if body.outcome not in OUTCOMES:
        raise HTTPException(status_code=422, detail=f"Outcome must be one of: {', '.join(sorted(OUTCOMES))}.")
    with get_session() as db:
        inquiry = db.scalar(select(InboundInquiry).where(InboundInquiry.call_id == call_id))
        if not inquiry:
            raise HTTPException(status_code=404, detail="Inquiry not found.")
        inquiry.outcome = body.outcome
        db.flush()
        return _row(inquiry)
