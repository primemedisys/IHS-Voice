"""
app/routes/v1/staff.py
──────────────────────
Staff dashboard API. Every request needs the header  X-API-Key: <ADMIN_API_KEY>.

Sections in this file
  1. Shared helpers            time + response formatting
  2. Overview & analytics      GET  /staff/overview
                               GET  /staff/overview/analytics
     Callbacks & inquiries     GET  /staff/callbacks
                               POST /staff/callbacks/{id}/status
                               GET  /staff/inquiries
  3. People (callers)          GET  /staff/callers
                               GET  /staff/callers/{id}
                               POST /staff/callers/{id}/status
  4. Bot config                GET  /staff/config
                               GET/PUT /staff/config/{key}
                               GET  /staff/config/{key}/history
                               POST /staff/config/{key}/rollback
  5. Patients                  GET  /staff/patients
                               GET/PATCH /staff/patients/{id}
                               POST /staff/patients/{id}/stage
                               POST /staff/patients/{id}/surgery-completed
                               GET/PUT /staff/patients/{id}/surgery-plan
     Instructions & Q&A        POST /staff/patients/{id}/instructions
                               PUT/POST /staff/instructions/{id}/...
                               POST /staff/patients/{id}/questions
                               PUT/POST /staff/questions/{id}/...

Approve / decline only change status columns. Nothing is ever deleted.
"""

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.database import get_session

from app.agent.shared.loader import invalidate
from app.domain import stages as S
from app.services.shared import bot_config
from app.services.shared import callback_translation

from app.models.appointment import Appointment
from app.models.callback import Callback
from app.models.call_logs import CallLog
from app.models.call_message import CallMessage
from app.models.call_summary import CallSummary
from app.models.caller import Caller
from app.models.inbound_inquiry import InboundInquiry
from app.models.appointment_attempt import AppointmentAttempt

from app.routes.v1.appointments import _require_key
from app.services.outbound.appointments import IST
from app.services.shared.caller_decisions import approve_caller, decline_caller
from app.services.shared import instructions as instruction_service
from app.services.shared import patient_admin
from app.services.shared import patient_bookings
from app.services.shared import patient_categories
from app.services.shared import opd_visits
from app.services.shared import person_deletion
from app.services.shared import stages as stage_service
from app.services.shared import surgery_plans
from app.services.shared.stages import StageError

router = APIRouter(prefix="/staff", tags=["staff"], dependencies=[Depends(_require_key)])


class OpdVisitAction(BaseModel):
    updated_by: str | None = Field(default=None, max_length=100)


@router.post("/patients/{patient_id}/opd-visit/{action}")
async def change_opd_visit(patient_id: int, action: Literal["start", "complete"], body: OpdVisitAction) -> dict:
    try:
        return await asyncio.to_thread(opd_visits.change_visit, patient_id, action, body.updated_by)
    except opd_visits.VisitError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class CategoryPatients(BaseModel):
    patient_ids: list[int] = Field(min_length=1, max_length=500)


@router.get("/patient-categories")
async def patient_category_list() -> list[dict]:
    return await asyncio.to_thread(patient_categories.list_categories)


@router.post("/patient-categories", status_code=201)
async def patient_category_create(body: CategoryCreate) -> dict:
    try:
        return await asyncio.to_thread(patient_categories.create_category, body.name)
    except patient_categories.CategoryError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.delete("/patient-categories/{category_id}")
async def patient_category_delete(category_id: int) -> dict:
    if not await asyncio.to_thread(patient_categories.delete_category, category_id):
        raise HTTPException(status_code=404, detail="Category not found.")
    return {"deleted": True}


@router.get("/patient-categories/{category_id}/patients")
async def patient_category_patients(category_id: int) -> list[dict]:
    try:
        return await asyncio.to_thread(patient_categories.list_category_patients, category_id)
    except patient_categories.CategoryError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.post("/patient-categories/{category_id}/patients")
async def patient_category_add_patients(category_id: int, body: CategoryPatients) -> dict:
    try:
        return await asyncio.to_thread(patient_categories.add_patients, category_id, body.patient_ids)
    except patient_categories.CategoryError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.delete("/patient-categories/{category_id}/patients/{patient_id}")
async def patient_category_remove_patient(category_id: int, patient_id: int) -> dict:
    if not await asyncio.to_thread(patient_categories.remove_patient, category_id, patient_id):
        raise HTTPException(status_code=404, detail="Category membership not found.")
    return {"removed": True}


@router.get("/patients/{patient_id}/categories")
async def patient_categories_for_patient(patient_id: int) -> list[dict]:
    try:
        return await asyncio.to_thread(patient_categories.list_patient_categories, patient_id)
    except patient_categories.CategoryError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.get("/person-management")
async def person_management(kind: Literal["patient", "caller"] = "patient", q: str = "", offset: int = 0, limit: int = 50) -> dict:
    def fetch():
        from app.models.patient import Patient
        with get_session() as db:
            if kind == "patient":
                query = select(Patient)
                if q.strip():
                    query = query.where(or_(Patient.full_name.ilike(f"%{q.strip()}%"), Patient.phone_number.ilike(f"%{q.strip()}%")))
                records = list(db.scalars(query.order_by(Patient.id.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 100) + 1)))
                rows = [{"id": p.id, "name": p.full_name, "phone": p.phone_number, "status": p.care_stage} for p in records]
            else:
                query = select(Caller).where(Caller.patient_id.is_(None), ~select(Patient.id).where(Patient.phone_number == Caller.phone).exists())
                if q.strip():
                    query = query.where(or_(Caller.name.ilike(f"%{q.strip()}%"), Caller.phone.ilike(f"%{q.strip()}%")))
                records = list(db.scalars(query.order_by(Caller.id.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 100) + 1)))
                rows = [{"id": c.id, "name": c.name, "phone": c.phone, "status": c.status} for c in records]
            size = min(max(limit, 1), 100)
            return {"items": rows[:size], "has_more": len(rows) > size}
    return await asyncio.to_thread(fetch)


@router.delete("/person-management/{kind}/{person_id}")
async def delete_managed_person(kind: Literal["patient", "caller"], person_id: int) -> dict:
    try:
        deleted = await asyncio.to_thread(person_deletion.delete_person_with_call_recheck, kind, person_id)
    except person_deletion.DeletionConflict as error:
        raise HTTPException(status_code=409, detail=str(error))
    if not deleted:
        raise HTTPException(status_code=404, detail="Person not found")
    return {"deleted": True}


@router.post("/person-management/patient/{patient_id}/reconcile-calls")
async def reconcile_patient_calls_for_deletion(patient_id: int) -> dict:
    """Refresh provider-confirmed call end times; never perform the deletion."""
    try:
        return await asyncio.to_thread(person_deletion.reconcile_patient_call_ends, patient_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except Exception:
        raise HTTPException(status_code=503, detail="Could not check call status with the provider.")


class StatusUpdate(BaseModel):
    status: Literal["pending", "approved", "declined"]


# ==================================================
# 1. SHARED HELPERS
# ==================================================

def _ist(value: datetime | None) -> str | None:
    return value.astimezone(IST).isoformat() if value else None


def _callback_row(callback: Callback, inquiry: InboundInquiry | None) -> dict:
    return {
        "id": callback.id,
        "call_id": callback.call_id,
        "name": callback.name or (inquiry.name if inquiry else None),
        "phone": callback.phone,
        "date_of_birth": callback.date_of_birth,
        "issue": callback.issue,
        "urgency": callback.urgency,
        "reason": callback.reason,
        "preferred_slot": callback.preferred_slot,
        "status": callback.status,
        "created_at": _ist(callback.created_at),
        "patient_type": inquiry.patient_type if inquiry else None,
        "symptoms": inquiry.symptoms if inquiry else None,
        "started_when": inquiry.started_when if inquiry else None,
        "severity": inquiry.severity if inquiry else None,
        "prior_treatment": inquiry.prior_treatment if inquiry else None,
        "summary": inquiry.summary if inquiry else None,
        "recording_url": inquiry.recording_url if inquiry else None,
    }


def _overview() -> dict:
    start_of_today = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    with get_session() as db:
        callback_counts = dict(db.execute(select(Callback.status, func.count()).group_by(Callback.status)).all())
        urgent_pending = db.scalar(select(func.count()).select_from(Callback).where(
            Callback.status == "pending", Callback.urgency.in_(("urgent", "emergency")))) or 0
        calls_today = db.scalar(select(func.count()).select_from(InboundInquiry).where(
            InboundInquiry.call_started_at >= start_of_today.astimezone(timezone.utc))) or 0
        reminder_counts = dict(db.execute(select(Appointment.status, func.count()).group_by(Appointment.status)).all())
    return {
        "callbacks": callback_counts,
        "urgent_pending": urgent_pending,
        "inbound_calls_today": calls_today,
        "reminders": reminder_counts,
    }


# ==================================================
# 2. OVERVIEW, ANALYTICS, CALLBACKS & INQUIRIES
#    GET  /staff/overview
#    GET  /staff/overview/analytics
#    GET  /staff/callbacks
#    POST /staff/callbacks/{id}/status
#    GET  /staff/inquiries
# ==================================================

def _analytics_period(period: str) -> tuple[datetime, datetime]:
    """Return the selected period boundaries in the clinic's IST timezone."""
    now = datetime.now(IST)

    if period == "day":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "week":
        start = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    else:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    return start.astimezone(timezone.utc), now.astimezone(timezone.utc)


def _analytics_datetime(value: datetime | None) -> str | None:
    if not value:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(IST).isoformat()


def _overview_analytics(period: str) -> dict:
    start, end = _analytics_period(period)

    with get_session() as db:
        # Inbound calls: one inquiry row represents one inbound call.
        inquiries = list(db.scalars(
            select(InboundInquiry)
            .where(
                InboundInquiry.call_started_at >= start,
                InboundInquiry.call_started_at <= end,
            )
            .order_by(InboundInquiry.call_started_at.desc())
        ))

        # Outbound calls: one appointment attempt represents one attempt.
        attempts = list(db.scalars(
            select(AppointmentAttempt)
            .where(
                AppointmentAttempt.placed_at >= start,
                AppointmentAttempt.placed_at <= end,
            )
            .order_by(AppointmentAttempt.placed_at.desc())
        ))

        # Pending follow-ups and clinical alerts.
        pending_callbacks = list(db.scalars(
            select(Callback)
            .where(Callback.status == "pending")
            .order_by(Callback.created_at.desc())
            .limit(20)
        ))

        urgent_callbacks = list(db.scalars(
            select(Callback)
            .where(
                Callback.status == "pending",
                Callback.urgency.in_(("urgent", "emergency")),
            )
            .order_by(
                case(
                    (Callback.urgency == "emergency", 0),
                    (Callback.urgency == "urgent", 1),
                    else_=2,
                ),
                Callback.created_at.desc(),
            )
            .limit(20)
        ))

        # Build a single recent-activity list.
        recent = []

        for inquiry in inquiries[:30]:
            recent.append({
                "type": "inbound",
                "name": inquiry.name or "Unknown caller",
                "phone": inquiry.phone,
                "description": inquiry.condition or inquiry.summary or "Inbound call",
                "status": inquiry.outcome or "open",
                "created_at": _analytics_datetime(inquiry.call_started_at),
            })

        appointments_by_id = {
            row.id: row
            for row in db.scalars(
                select(Appointment).where(
                    Appointment.id.in_(
                        {attempt.appointment_id for attempt in attempts}
                    )
                )
            )
        } if attempts else {}

        for attempt in attempts[:30]:
            appointment = appointments_by_id.get(attempt.appointment_id)
            recent.append({
                "type": "outbound",
                "name": appointment.patient_name if appointment else "Patient",
                "phone": appointment.phone if appointment else None,
                "description": "Appointment reminder call",
                "status": attempt.outcome or (
                    "answered" if attempt.answered else "unknown"
                ),
                "created_at": _analytics_datetime(attempt.placed_at),
            })

        recent.sort(
            key=lambda item: item["created_at"] or "",
            reverse=True,
        )

        # Inbound outcome classification.
        inbound_answered = sum(
            1 for row in inquiries
            if row.outcome in ("completed", "transferred")
        )
        inbound_missed = sum(
            1 for row in inquiries
            if row.outcome == "abandoned"
        )

        # Outbound outcome classification.
        outbound_answered = sum(
            1 for row in attempts
            if row.answered is True
            or row.outcome in ("answered", "completed")
        )
        outbound_missed = sum(
            1 for row in attempts
            if row.outcome in ("no_answer", "busy")
        )
        outbound_failed = sum(
            1 for row in attempts
            if row.outcome == "failed"
        )

        inbound_total = len(inquiries)
        outbound_total = len(attempts)
        total_calls = inbound_total + outbound_total

        answered_calls = inbound_answered + outbound_answered
        missed_calls = inbound_missed + outbound_missed
        failed_calls = outbound_failed

        # Group calls into chart buckets.
        bucket_format = "%H:00" if period == "day" else "%d %b"
        activity = {}

        for inquiry in inquiries:
            local_time = inquiry.call_started_at
            if local_time.tzinfo is None:
                local_time = local_time.replace(tzinfo=timezone.utc)
            label = local_time.astimezone(IST).strftime(bucket_format)
            activity.setdefault(label, {"label": label, "inbound": 0, "outbound": 0})
            activity[label]["inbound"] += 1

        for attempt in attempts:
            local_time = attempt.placed_at
            if local_time.tzinfo is None:
                local_time = local_time.replace(tzinfo=timezone.utc)
            label = local_time.astimezone(IST).strftime(bucket_format)
            activity.setdefault(label, {"label": label, "inbound": 0, "outbound": 0})
            activity[label]["outbound"] += 1

        activity_rows = sorted(activity.values(), key=lambda row: row["label"])

        return {
            "period": period,
            "range": {
                "start": _analytics_datetime(start),
                "end": _analytics_datetime(end),
            },
            "summary": {
                "total_calls": total_calls,
                "inbound_calls": inbound_total,
                "outbound_calls": outbound_total,
                "answered_calls": answered_calls,
            },
            "outcomes": {
                "connected": answered_calls,
                "missed": missed_calls,
                "failed": failed_calls,
            },
            "activity": activity_rows,
            "follow_ups": {
                "pending_count": len(pending_callbacks),
                "items": [
                    {
                        "id": row.id,
                        "name": row.name,
                        "phone": row.phone,
                        "issue": row.issue,
                        "urgency": row.urgency,
                        "created_at": _analytics_datetime(row.created_at),
                    }
                    for row in pending_callbacks
                ],
            },
            "clinical_alerts": {
                "count": len(urgent_callbacks),
                "items": [
                    {
                        "id": row.id,
                        "name": row.name,
                        "phone": row.phone,
                        "issue": row.issue,
                        "urgency": row.urgency,
                        "created_at": _analytics_datetime(row.created_at),
                    }
                    for row in urgent_callbacks
                ],
            },
            "recent_activity": recent[:20],
            # Separate lists keep one busy direction from hiding the other
            # when the dashboard switches between inbound and outbound.
            "recent_activity_by_type": {
                direction: [item for item in recent if item["type"] == direction][:20]
                for direction in ("inbound", "outbound")
            },
        }


@router.get("/overview/analytics")
async def overview_analytics(
    period: Literal["day", "week", "month"] = "day",
) -> dict:
    return await asyncio.to_thread(_overview_analytics, period)


# ---------- callbacks & inquiries (the dashboard follow-up cards) ----------

def _list_callbacks(status: str | None, limit: int) -> list[dict]:
    priority = case((Callback.urgency == "emergency", 0), (Callback.urgency == "urgent", 1), else_=2)
    query = (
        select(Callback, InboundInquiry)
        .outerjoin(InboundInquiry, InboundInquiry.call_id == Callback.call_id)
        .order_by(priority, Callback.created_at.desc())
        .limit(limit)
    )
    if status:
        query = query.where(Callback.status == status)
    with get_session() as db:
        return [_callback_row(callback, inquiry) for callback, inquiry in db.execute(query).all()]


def _set_callback_status(callback_id: int, status: str) -> dict | None:
    with get_session() as db:
        callback = db.get(Callback, callback_id)
        if not callback:
            return None
        callback.status = status
        inquiry = db.scalar(select(InboundInquiry).where(InboundInquiry.call_id == callback.call_id))
        return _callback_row(callback, inquiry)


def _list_inquiries(limit: int) -> list[dict]:
    with get_session() as db:
        rows = db.scalars(select(InboundInquiry).order_by(InboundInquiry.call_started_at.desc()).limit(limit))
        return [
            {
                "id": r.id,
                "call_id": r.call_id,
                "phone": r.phone,
                "name": r.name,
                "patient_type": r.patient_type,
                "identity_status": r.identity_status,
                "condition": r.condition,
                "symptoms": r.symptoms,
                "severity": r.severity,
                "wants_appointment": r.wants_appointment,
                "wants_receptionist": r.wants_receptionist,
                "preferred_date": r.preferred_date.isoformat() if r.preferred_date else None,
                "preferred_time": r.preferred_time,
                "preferred_slot_text": r.preferred_slot_text,
                "transfer_status": r.transfer_status,
                "outcome": r.outcome,
                "summary": r.summary,
                "recording_url": r.recording_url,
                "call_started_at": _ist(r.call_started_at),
            }
            for r in rows
        ]


@router.get("/overview")
async def overview() -> dict:
    return await asyncio.to_thread(_overview)


@router.get("/callbacks")
async def list_callbacks(status: str | None = None, limit: int = 200) -> list[dict]:
    return await asyncio.to_thread(_list_callbacks, status, min(max(limit, 1), 500))


@router.get("/callbacks/{callback_id}/issue-translation")
async def callback_issue_translation(callback_id: int) -> dict:
    def read_issue():
        with get_session() as db:
            callback = db.get(Callback, callback_id)
            return callback.issue if callback else None

    issue = await asyncio.to_thread(read_issue)
    if issue is None:
        raise HTTPException(status_code=404, detail="Callback request not found")
    english = await asyncio.to_thread(callback_translation.translate_issue, issue)
    if not english:
        raise HTTPException(status_code=503, detail="Translation unavailable")
    return {"original": issue, "english": english}


@router.post("/callbacks/{callback_id}/status")
async def update_callback_status(callback_id: int, body: StatusUpdate) -> dict:
    row = await asyncio.to_thread(_set_callback_status, callback_id, body.status)
    if not row:
        raise HTTPException(status_code=404, detail="Callback request not found")
    return row


@router.get("/inquiries")
async def list_inquiries(limit: int = 100) -> list[dict]:
    return await asyncio.to_thread(_list_inquiries, min(max(limit, 1), 500))



# ==================================================
# 3. PEOPLE — one row per phone number, with their calls and conversations
#    GET  /staff/callers
#    GET  /staff/callers/{caller_id}
#    POST /staff/callers/{caller_id}/status
# ==================================================


class DecisionUpdate(BaseModel):
    status: Literal["approved", "declined"]
    # optional corrections when approving (the dashboard may omit them)
    name: str | None = Field(default=None, max_length=200)
    date_of_birth: date | None = None
    age: int | None = Field(default=None, ge=0, le=120)
    location: str | None = Field(default=None, max_length=200)
    preferred_language: Literal["en", "hi", "or"] | None = None
    updated_by: str | None = Field(default=None, max_length=100)


def _caller_row(c: Caller) -> dict:
    return {
        "id": c.id, "name": c.name, "phone": c.phone, "status": c.status, "patient_id": c.patient_id,
        "date_of_birth": c.date_of_birth, "age": c.age, "location": c.location,
        "age_recorded_on": c.age_recorded_on.isoformat() if c.age_recorded_on else None,
        "total_calls": c.total_calls, "first_call_at": _ist(c.first_call_at), "last_call_at": _ist(c.last_call_at),
    }


def _list_callers(status: str | None, limit: int) -> list[dict]:
    query = select(Caller).order_by(Caller.last_call_at.desc()).limit(limit)
    if status:
        query = query.where(Caller.status == status)
    with get_session() as db:
        return [_caller_row(c) for c in db.scalars(query)]


def _caller_detail(caller_id: int) -> dict | None:
    """The person, then each of their calls with its summary, its conversation and its follow-up tasks."""
    with get_session() as db:
        caller = db.get(Caller, caller_id)
        if not caller:
            return None
        logs = list(db.scalars(select(CallLog).where(CallLog.caller_id == caller_id).order_by(CallLog.started_at.desc())))
        call_ids = [log.call_id for log in logs]

        summaries = {s.call_id: s.summary for s in db.scalars(select(CallSummary).where(CallSummary.call_id.in_(call_ids)))}
        messages: dict[str, list[dict]] = {}
        for m in db.scalars(select(CallMessage).where(CallMessage.caller_id == caller_id).order_by(CallMessage.seq)):
            messages.setdefault(m.call_id, []).append(
                {"seq": m.seq, "role": m.role, "text": m.text, "text_en": m.text_en, "language": m.language}
            )
        callbacks: dict[str, list[dict]] = {}
        for cb in db.scalars(select(Callback).where(Callback.caller_id == caller_id).order_by(Callback.id)):
            callbacks.setdefault(cb.call_id, []).append(
                {"id": cb.id, "issue": cb.issue, "urgency": cb.urgency, "status": cb.status,
                 "reason": cb.reason, "preferred_slot": cb.preferred_slot}
            )
        return {
            **_caller_row(caller),
            "calls": [
                {
                    "call_id": log.call_id,
                    "direction": log.direction or "unknown",
                    "assistant_notes": log.assistant_notes,
                    "appointment_id": log.appointment_id,
                    "started_at": _ist(log.started_at),
                    "summary": summaries.get(log.call_id),
                    "messages": messages.get(log.call_id, []),
                    "callbacks": callbacks.get(log.call_id, []),
                }
                for log in logs
            ],
        }


@router.get("/callers")
async def list_callers(status: str | None = None, limit: int = 200) -> list[dict]:
    """One row per person (not per call). ?status=open|approved|declined"""
    return await asyncio.to_thread(_list_callers, status, min(max(limit, 1), 500))


@router.get("/callers/{caller_id}")
async def caller_detail(caller_id: int) -> dict:
    row = await asyncio.to_thread(_caller_detail, caller_id)
    if not row:
        raise HTTPException(status_code=404, detail="Caller not found")
    return row


@router.post("/callers/{caller_id}/status")
async def update_caller_status(caller_id: int, body: DecisionUpdate) -> dict:
    """Approve or decline the PERSON. Approve creates/links the patient (staff may correct name/age/DOB)."""
    try:
        if body.status == "approved":
            result = await asyncio.to_thread(
                approve_caller, caller_id, body.name, body.date_of_birth,
                body.preferred_language, body.updated_by, body.age, body.location,
            )
        else:
            result = await asyncio.to_thread(decline_caller, caller_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error))
    if not result:
        raise HTTPException(status_code=404, detail="Caller not found")
    return result


# ==================================================
# 4. BOT CONFIG — the doctor's answers, edited live
#    GET  /staff/config
#    GET  /staff/config/{key}
#    PUT  /staff/config/{key}
#    GET  /staff/config/{key}/history
#    POST /staff/config/{key}/rollback
# ==================================================


class ConfigUpdate(BaseModel):
    value: dict
    updated_by: str | None = None


class RollbackBody(BaseModel):
    version: int
    updated_by: str | None = None


@router.get("/config")
async def list_bot_config() -> list[dict]:
    """Every config file the bot reads, with its version and who changed it last."""
    return await asyncio.to_thread(bot_config.list_config)


@router.get("/config/{key}")
async def get_bot_config(key: str) -> dict:
    """One config file, value included, for the editor."""
    row = await asyncio.to_thread(bot_config.get_config, key)
    if not row:
        raise HTTPException(status_code=404, detail=f"No config row for '{key}' (run the seed script)")
    return row


@router.put("/config/{key}")
async def save_bot_config(key: str, body: ConfigUpdate) -> dict:
    """Save one config file. The new text is live on the very next call."""
    try:
        row = await asyncio.to_thread(bot_config.save_config, key, body.value, body.updated_by)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    invalidate(key)          # this process: 0 seconds
    if key == "fixed_replies":
        from app.speech.factory import request_fixed_prewarm
        request_fixed_prewarm()
    return row


@router.get("/config/{key}/history")
async def bot_config_history(key: str, limit: int = 50) -> list[dict]:
    """The last saves of one file, newest first."""
    return await asyncio.to_thread(bot_config.history, key, min(max(limit, 1), 200))


@router.post("/config/{key}/rollback")
async def rollback_bot_config(key: str, body: RollbackBody) -> dict:
    """Put an old version back as a new version."""
    try:
        row = await asyncio.to_thread(bot_config.rollback_config, key, body.version, body.updated_by)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    invalidate(key)
    if key == "fixed_replies":
        from app.speech.factory import request_fixed_prewarm
        request_fixed_prewarm()
    return row

# ==================================================
# 5. PATIENTS — records, stage moves, surgery plan,
#    doctor-approved instructions and Q&A
#    GET   /staff/patients
#    GET   /staff/patients/{patient_id}
#    PATCH /staff/patients/{patient_id}
#    POST  /staff/patients/{patient_id}/stage
#    POST  /staff/patients/{patient_id}/surgery-completed
#    GET   /staff/patients/{patient_id}/surgery-plan
#    PUT   /staff/patients/{patient_id}/surgery-plan
#    POST  /staff/patients/{patient_id}/instructions
#    PUT   /staff/instructions/{instruction_id}
#    POST  /staff/instructions/{instruction_id}/approve
#    POST  /staff/instructions/{instruction_id}/archive
#    POST  /staff/patients/{patient_id}/questions
#    PUT   /staff/questions/{question_id}
#    POST  /staff/questions/{question_id}/approve
#    POST  /staff/questions/{question_id}/archive
# ==================================================


class PatientUpdate(BaseModel):
    full_name: str | None = Field(default=None, max_length=200)
    phone_number: str | None = Field(default=None, max_length=30)
    location: str | None = Field(default=None, max_length=200)
    date_of_birth: date | None = None
    age: int | None = Field(default=None, ge=0, le=120)
    preferred_language: Literal["en", "hi", "or"] | None = None
    call_opted_out: bool | None = None
    reminder_consent: bool | None = None
    notes: str | None = None
    updated_by: str | None = Field(default=None, max_length=100)


StageName = Literal["opd", "pre_op", "post_op"]


class InstructionBody(BaseModel):
    instruction_text: str = Field(min_length=1, max_length=4000)
    language: Literal["en", "hi", "or"] | None = None
    stage: StageName | None = None            # new items only; default = the patient's current stage
    user: str | None = Field(default=None, max_length=100)


class QuestionBody(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=4000)
    language: Literal["en", "hi", "or"] | None = None
    stage: StageName | None = None            # new items only; default = the patient's current stage
    user: str | None = Field(default=None, max_length=100)


class ApproveBody(BaseModel):
    approved_by: str = Field(min_length=1, max_length=100)


async def _require_patient(patient_id: int) -> None:
    if not await asyncio.to_thread(patient_admin.exists, patient_id):
        raise HTTPException(status_code=404, detail="Patient not found")


_STATUS_BY_CODE = {"not_found": 404, "invalid_stage": 400, "invalid": 400}     # every other stage rule -> 409


def _stage_http(error: StageError) -> HTTPException:
    return HTTPException(status_code=_STATUS_BY_CODE.get(error.code, 409), detail=str(error))


@router.get("/patients")
async def list_patients(q: str | None = None, limit: int = 100, stage: str | None = None) -> list[dict]:
    """Patients with their current `stage`. ?stage=opd|pre_op|post_op filters."""
    try:
        return await asyncio.to_thread(patient_admin.list_patients, q, min(max(limit, 1), 500), stage)
    except StageError as error:
        raise _stage_http(error)


@router.get("/patients/{patient_id}")
async def patient_profile(patient_id: int, stage: str | None = None) -> dict:
    """Profile with stage, episode history, surgery plan and the instructions / Q&A of ONE stage
    (?stage= to look at another stage; default = the patient's current stage)."""
    try:
        row = await asyncio.to_thread(patient_admin.get_profile, patient_id, stage)
    except StageError as error:
        raise _stage_http(error)
    if not row:
        raise HTTPException(status_code=404, detail="Patient not found")
    return row

@router.post("/patients/{patient_id}/cancel-opd")
async def cancel_opd_registration(patient_id: int) -> dict:
    """Return an OPD patient to the New Callers list."""
    try:
        return await asyncio.to_thread(
            patient_admin.cancel_opd_registration,
            patient_id,
        )
    except StageError as error:
        raise _stage_http(error)


class StageMove(BaseModel):
    to_stage: StageName
    updated_by: str | None = Field(default=None, max_length=100)


class BookingCreate(BaseModel):
    appointment_at: datetime
    stage: StageName | None = None
    source_callback_id: int | None = Field(default=None, ge=1)
    updated_by: str | None = Field(default=None, max_length=100)


class BookingChange(BaseModel):
    action: Literal["reschedule", "complete", "cancel"]
    appointment_at: datetime | None = None
    updated_by: str | None = Field(default=None, max_length=100)


class CalendarBookingCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    phone: str = Field(min_length=8, max_length=20)
    appointment_at: datetime
    stage: StageName | None = None
    updated_by: str | None = Field(default=None, max_length=100)


@router.get("/bookings")
async def list_calendar_bookings(start: datetime, end: datetime) -> list[dict]:
    """All bookings in a date range for the dashboard calendar."""
    try:
        return await asyncio.to_thread(patient_bookings.list_bookings_range, start, end)
    except patient_bookings.BookingError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.post("/bookings", status_code=201)
async def create_calendar_booking(body: CalendarBookingCreate) -> dict:
    """Add a confirmed booking from the calendar; a new phone creates the patient record."""
    try:
        return await asyncio.to_thread(
            patient_bookings.create_booking_for_person, body.name, body.phone,
            body.appointment_at, body.stage, body.updated_by)
    except patient_bookings.BookingError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.get("/booking-requests")
async def list_pending_booking_requests() -> list[dict]:
    """Pending appointment callbacks across all callers (not confirmed bookings)."""
    return await asyncio.to_thread(patient_bookings.list_pending_requests)


@router.get("/patients/{patient_id}/bookings")
async def list_patient_bookings(patient_id: int) -> list[dict]:
    try:
        return await asyncio.to_thread(patient_bookings.list_bookings, patient_id)
    except patient_bookings.BookingError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.get("/patients/{patient_id}/booking-requests")
async def list_patient_booking_requests(patient_id: int) -> list[dict]:
    try:
        return await asyncio.to_thread(patient_bookings.list_requests, patient_id)
    except patient_bookings.BookingError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.post("/patients/{patient_id}/bookings", status_code=201)
async def create_patient_booking(patient_id: int, body: BookingCreate) -> dict:
    try:
        return await asyncio.to_thread(
            patient_bookings.create_booking, patient_id, body.appointment_at, body.stage,
            body.updated_by, body.source_callback_id)
    except patient_bookings.BookingError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.patch("/bookings/{booking_id}")
async def update_patient_booking(booking_id: int, body: BookingChange) -> dict:
    try:
        return await asyncio.to_thread(
            patient_bookings.change_booking, booking_id, body.action, body.appointment_at, body.updated_by)
    except patient_bookings.BookingError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.get("/bookings/{booking_id}/history")
async def patient_booking_history(booking_id: int) -> list[dict]:
    try:
        return await asyncio.to_thread(patient_bookings.list_history, booking_id)
    except patient_bookings.BookingError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


@router.post("/patients/{patient_id}/stage")
async def move_patient_stage(patient_id: int, body: StageMove) -> dict:
    """Move a patient: opd -> pre_op -> post_op (or pre_op -> opd when surgery is cancelled).
    One transaction; a refused move changes nothing."""
    try:
        return await asyncio.to_thread(stage_service.move_patient_stage, patient_id, body.to_stage, body.updated_by)
    except StageError as error:
        raise _stage_http(error)


class SurgeryCompleteBody(BaseModel):
    actual_date: date
    updated_by: str | None = Field(default=None, max_length=100)


@router.post("/patients/{patient_id}/surgery-completed")
async def complete_surgery(patient_id: int, body: SurgeryCompleteBody) -> dict:
    """Record the day the surgery happened and move the patient to post-op in ONE transaction.
    The plan is marked completed and the post-op episode gets its own copy of it."""
    try:
        result = await asyncio.to_thread(
            stage_service.move_patient_stage, patient_id, S.POST_OP, body.updated_by, body.actual_date)
    except StageError as error:
        raise _stage_http(error)
    plan = await asyncio.to_thread(surgery_plans.get_plan, patient_id)
    return {**result, "surgery_plan": plan}


class SurgeryPlanBody(BaseModel):
    procedure_name: str | None = Field(default=None, max_length=200)
    planned_date: date | None = None
    actual_date: date | None = None
    surgeon: str | None = Field(default=None, max_length=200)
    hospital: str | None = Field(default=None, max_length=200)
    status: Literal["planned", "postponed", "completed", "cancelled"] | None = None
    notes: str | None = Field(default=None, max_length=4000)
    updated_by: str | None = Field(default=None, max_length=100)


@router.get("/patients/{patient_id}/surgery-plan")
async def get_surgery_plan(patient_id: int) -> dict:
    """The plan of the patient's active episode (plan is null for an OPD patient)."""
    await _require_patient(patient_id)
    stage = await asyncio.to_thread(stage_service.resolve_patient_stage, patient_id)
    plan = await asyncio.to_thread(surgery_plans.get_plan, patient_id)
    return {"stage": stage, "plan": plan}


@router.put("/patients/{patient_id}/surgery-plan")
async def save_surgery_plan(patient_id: int, body: SurgeryPlanBody) -> dict:
    """Create or update the plan. Only the fields sent are changed. The patient must be in pre-op or post-op."""
    await _require_patient(patient_id)
    fields = body.model_dump(exclude_unset=True)
    user = fields.pop("updated_by", None)
    try:
        plan = await asyncio.to_thread(surgery_plans.upsert_plan, patient_id, fields, user)
    except StageError as error:
        raise _stage_http(error)
    return {"plan": plan}


@router.patch("/patients/{patient_id}")
async def edit_patient(patient_id: int, body: PatientUpdate) -> dict:
    fields = body.model_dump(exclude_unset=True)
    updated_by = fields.pop("updated_by", None)
    try:
        row = await asyncio.to_thread(patient_admin.update_patient, patient_id, fields, updated_by)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    except IntegrityError:
        raise HTTPException(status_code=409, detail="A pending reminder already exists for the new phone and time.")
    if not row:
        raise HTTPException(status_code=404, detail="Patient not found")
    return row


# ---- instructions (what the bot may say about this patient) ----

@router.post("/patients/{patient_id}/instructions", status_code=201)
async def add_instruction(patient_id: int, body: InstructionBody) -> dict:
    await _require_patient(patient_id)
    stage = body.stage or await asyncio.to_thread(stage_service.resolve_patient_stage, patient_id)
    return await asyncio.to_thread(
        instruction_service.create_instruction, patient_id, body.instruction_text,
        body.language, stage, body.user)


@router.put("/instructions/{instruction_id}")
async def edit_instruction(instruction_id: int, body: InstructionBody) -> dict:
    """Draft: edited in place. Approved: a NEW draft version is created; the approved one stays live until approval."""
    row = await asyncio.to_thread(
        instruction_service.update_instruction, instruction_id, body.instruction_text, body.language, body.user)
    if not row:
        raise HTTPException(status_code=409, detail="Instruction not found or archived")
    return row


@router.post("/instructions/{instruction_id}/approve")
async def approve_instruction(instruction_id: int, body: ApproveBody) -> dict:
    row = await asyncio.to_thread(instruction_service.approve_instruction, instruction_id, body.approved_by)
    if not row:
        raise HTTPException(status_code=409, detail="Only a draft instruction can be approved")
    return row


@router.post("/instructions/{instruction_id}/archive")
async def archive_instruction(instruction_id: int) -> dict:
    if not await asyncio.to_thread(instruction_service.archive_instruction, instruction_id):
        raise HTTPException(status_code=404, detail="Instruction not found")
    return {"id": instruction_id, "status": "archived"}


# ---- questions & answers (approved by the doctor) ----

@router.post("/patients/{patient_id}/questions", status_code=201)
async def add_question(patient_id: int, body: QuestionBody) -> dict:
    await _require_patient(patient_id)
    stage = body.stage or await asyncio.to_thread(stage_service.resolve_patient_stage, patient_id)
    return await asyncio.to_thread(
        instruction_service.create_question, patient_id, body.question, body.answer,
        body.language, None, body.user, stage)


@router.put("/questions/{question_id}")
async def edit_question(question_id: int, body: QuestionBody) -> dict:
    row = await asyncio.to_thread(
        instruction_service.update_question, question_id, body.question, body.answer, body.language, body.user)
    if not row:
        raise HTTPException(status_code=409, detail="Question not found or archived")
    return row


@router.post("/questions/{question_id}/approve")
async def approve_question(question_id: int, body: ApproveBody) -> dict:
    row = await asyncio.to_thread(instruction_service.approve_question, question_id, body.approved_by)
    if not row:
        raise HTTPException(status_code=409, detail="Only a draft question can be approved")
    return row


@router.post("/questions/{question_id}/archive")
async def archive_question(question_id: int) -> dict:
    if not await asyncio.to_thread(instruction_service.archive_question, question_id):
        raise HTTPException(status_code=404, detail="Question not found")
    return {"id": question_id, "status": "archived"}
