"""
app/routes/v1/appointments.py
─────────────────────────────
Outbound reminder appointments API. Every request needs the header
X-API-Key: <ADMIN_API_KEY> (telephony callbacks live in outbound/plivo.py).

Sections in this file
  1. Auth key check              every /appointments request
  2. Request models              what the dashboard sends
  3. Patient & stage helpers     phone lookup, pre-op/post-op rules
  4. Create reminder             POST   /appointments
  5. Edit reminder               PUT    /appointments/{id}
  6. Delete / cancel             DELETE /appointments/{id}
  7. Excel import                POST   /appointments/import
  8. List reminders              GET    /appointments
  9. Call history                GET    /appointments/{id}/calls
 10. Call now                    POST   /appointments/{id}/call-now
 11. Attempts                    GET    /appointments/{id}/attempts
 12. Link patient                POST   /appointments/{id}/link-patient
"""

import asyncio
import hmac
from typing import Literal

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile
from datetime import date, datetime, timezone
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from sqlalchemy import delete, select

from app.config import settings
from app.database import get_session
from app.domain import stages as S

from app.models.appointment import Appointment
from app.models.appointment_attempt import AppointmentAttempt
from app.models.care_episode import CareEpisode
from app.models.patient import Patient
from app.models.surgery_plan import SurgeryPlan
from app.models.call_logs import CallLog
from app.models.call_message import CallMessage
from app.models.call_summary import CallSummary

from app.services.outbound import appointments as appointment_service
from app.services.outbound import place_call as outbound_service
from app.services.shared import patients as patient_service

router = APIRouter(prefix="/appointments", tags=["appointments"])


# ==================================================
# 1. AUTH KEY CHECK
# ==================================================

def _require_key(x_api_key: str = Header(default="")) -> None:
    """Reject requests without the right key. If no key is configured the endpoints stay switched off."""
    if not settings.ADMIN_API_KEY:
        raise HTTPException(status_code=503, detail="Admin API is off (ADMIN_API_KEY is not set)")
    if not hmac.compare_digest(x_api_key.encode(), settings.ADMIN_API_KEY.encode()):
        raise HTTPException(status_code=401, detail="Invalid API key")

# ==================================================
# 2. REQUEST MODELS
# ==================================================

class ManualAppointment(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    phone: str = Field(min_length=1, max_length=30)
    date_of_birth: date | None = None          # optional; when given, age is recalculated from it
    # age: age in years, required when a new patient is created without a date of birth
    appointment_at: datetime
    scheduled_call_at: datetime
    reminder_message: str = Field(min_length=1, max_length=4000)
    age: int | None = Field(default=None, ge=0, le=120)
    injury_details: str | None = Field(default=None, max_length=4000)
    language: str | None = None
    consent: bool
    patient_id: int | None = None
    stage: Literal["opd", "pre_op", "post_op"] = "opd"
    updated_by: str | None = Field(default=None, max_length=100)


# ==================================================
# 3. PATIENT & STAGE HELPERS
# ==================================================

def _resolve_patient_id(db, phone: str, patient_id: int | None) -> int | None:
    """Explicit patient_id must match the phone. Without it, link only on an exact phone match."""
    if patient_id is not None:
        patient = db.get(Patient, patient_id)
        if not patient:
            raise ValueError("Patient not found.")
        if patient.phone_number != phone:
            raise ValueError("The phone number does not match this patient's number.")
        if patient.call_opted_out or not patient.reminder_consent:
            raise ValueError("This patient has not consented to reminder calls.")
        return patient.id
    patient = db.scalar(select(Patient).where(Patient.phone_number == phone))
    return patient.id if patient else None


_STAGE_LABELS = {S.PRE_OP: "pre-op", S.POST_OP: "post-op"}


def _stage_links(db, patient_id: int | None, stage: str) -> dict:
    """A pre-op or post-op reminder must belong to a confirmed patient who has an ACTIVE episode in
    that stage and a suitable surgery plan: pre-op needs a plan (not cancelled); post-op needs the
    surgery marked completed."""
    label = _STAGE_LABELS.get(stage, stage)
    if not patient_id:
        raise ValueError(f"A {label} reminder must be linked to a confirmed patient.")
    episode = db.scalar(select(CareEpisode).where(
        CareEpisode.patient_id == patient_id, CareEpisode.status == S.EPISODE_ACTIVE,
        CareEpisode.stage == stage))
    if not episode:
        raise ValueError(f"This patient is not in {label}. Move them to {label} first.")
    plan = db.scalar(select(SurgeryPlan).where(SurgeryPlan.care_episode_id == episode.id))
    if stage == S.PRE_OP:
        if not plan or plan.status == S.PLAN_CANCELLED:
            raise ValueError("Add a surgery plan before scheduling a pre-op reminder.")
    elif not plan or plan.status != S.PLAN_COMPLETED:
        raise ValueError("Mark the surgery as completed before scheduling a post-op reminder.")
    return {"care_episode_id": episode.id, "surgery_plan_id": plan.id}


# Statuses that still occupy the patient's phone (one active reminder per patient).
_OPEN_STATUSES = ("pending", "calling", "expired")


def _open_reminder(db, patient_id: int, exclude_id: int | None = None):
    """An open reminder for this patient, other than the one being edited."""
    query = select(Appointment).where(
        Appointment.patient_id == patient_id,
        Appointment.status.in_(_OPEN_STATUSES),
    )
    if exclude_id is not None:
        query = query.where(Appointment.id != exclude_id)
    return db.scalar(query.order_by(Appointment.appointment_at))


def _open_conflict(row) -> str:
    when = row.appointment_at.astimezone(appointment_service.IST).strftime("%d %b %Y, %I:%M %p")
    return f"This patient already has a pending reminder on {when}. Cancel or complete it first."


# ==================================================
# 4. CREATE REMINDER — POST /appointments
# ==================================================

def save_manual_appointment(data: ManualAppointment) -> dict:
    name = data.name.strip()
    message = data.reminder_message.strip()
    phone = appointment_service._clean_phone(data.phone)

    if not name or not message:
        raise ValueError("Name and reminder message cannot be empty.")

    if not phone:
        raise ValueError("Invalid phone number.")

    if not data.consent:
        raise ValueError("Consent is required for reminder calls.")

    if (
        data.appointment_at.utcoffset() is None
        or data.scheduled_call_at.utcoffset() is None
    ):
        raise ValueError("Dates must include a timezone, such as +05:30.")

    now = datetime.now(timezone.utc)
    if data.appointment_at <= now:
        raise ValueError("Appointment time must be in the future.")

    if data.scheduled_call_at <= now:
        raise ValueError("Call time must be in the future.")

    language = data.language.strip().lower() if data.language else None
    if language not in (None, "en", "hi", "or"):
        raise ValueError("Language must be en, hi, or or.")

    with get_session() as db:
        if data.patient_id is not None:                    # patient chosen from the dropdown
            patient_id = _resolve_patient_id(db, phone, data.patient_id)
        else:                                              # brand-new patient
            if patient_service.find_by_phone(db, phone) is not None:
                raise ValueError(
                    "This phone number already exists. Use the existing patient or check the number."
                )
            # Pre-op / post-op reminders must be linked to an existing confirmed patient; never
            # create a new patient for them.
            if data.stage in S.EPISODE_STAGES:
                _stage_links(db, None, data.stage)
            if data.stage == S.OPD and data.date_of_birth is None and data.age is None:
                raise ValueError("Age or date of birth is required to create the patient record.")
            patient, _created = patient_service.ensure_patient(
                db, phone=phone, name=name, date_of_birth=data.date_of_birth, age=data.age,
                language=language, stage=data.stage, user=data.updated_by,
            )
            if patient.call_opted_out or not patient.reminder_consent:
                raise ValueError("This patient has not consented to reminder calls.")
            patient_id = patient.id

        links = _stage_links(db, patient_id, data.stage) if data.stage in S.EPISODE_STAGES else {}
        conflict = _open_reminder(db, patient_id)
        if conflict:
            raise ValueError(_open_conflict(conflict))
        appointment = Appointment(
            patient_id=patient_id,
            stage=data.stage,
            updated_by=data.updated_by,
            **links,
            patient_name=name,
            phone=phone,
            appointment_at=data.appointment_at,
            scheduled_call_at=data.scheduled_call_at,
            patient_age=(patient_service.age_from_dob(data.date_of_birth) if data.date_of_birth is not None else data.age),
            injury_details=(data.injury_details or "").strip() or None,
            reminder_message=message,
            language=language,
        )
        db.add(appointment)
        db.flush()
        return {"id": appointment.id, "status": "pending", "patient_id": appointment.patient_id,
                "stage": appointment.stage}


@router.post("", dependencies=[Depends(_require_key)], status_code=201)
async def create_appointment(data: ManualAppointment) -> dict:
    """Add one reminder appointment."""
    try:
        return await asyncio.to_thread(save_manual_appointment, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except IntegrityError:
        raise HTTPException(
            status_code=409,
            detail="An appointment with this phone and appointment time already exists.",
        )

# ==================================================
# 5. EDIT REMINDER — PUT /appointments/{id}
# ==================================================

def update_manual_appointment(appointment_id: int, data: ManualAppointment) -> dict:
    name = data.name.strip()
    message = data.reminder_message.strip()
    phone = appointment_service._clean_phone(data.phone)

    if not name or not message:
        raise ValueError("Name and reminder message cannot be empty.")
    if not phone:
        raise ValueError("Invalid phone number.")
    if not data.consent:
        raise ValueError("Consent is required for reminder calls.")
    if data.appointment_at.utcoffset() is None or data.scheduled_call_at.utcoffset() is None:
        raise ValueError("Dates must include a timezone, such as +05:30.")

    now = datetime.now(timezone.utc)
    if data.appointment_at <= now or data.scheduled_call_at <= now:
        raise ValueError("Appointment and call times must be in the future.")

    language = data.language.strip().lower() if data.language else None
    if language not in (None, "en", "hi", "or"):
        raise ValueError("Language must be en, hi, or or.")

    with get_session() as db:
        appointment = db.scalar(
            select(Appointment)
            .where(Appointment.id == appointment_id)
            .with_for_update()
        )
        if not appointment:
            raise HTTPException(status_code=404, detail="Appointment not found.")
        if appointment.status not in ("pending", "unconfirmed", "completed"):
            raise HTTPException(
                status_code=409,
                detail="Only pending, unconfirmed or completed reminders can be edited.",
            )
        if "stage" in data.model_fields_set and data.stage != appointment.stage:
            raise HTTPException(status_code=409, detail="The stage of a reminder cannot be changed.")

        if data.patient_id is not None:
            patient_id = _resolve_patient_id(db, phone, data.patient_id)
        elif appointment.patient_id is not None:
            # Keep the existing link only while the edited phone still belongs to that patient.
            linked = db.get(Patient, appointment.patient_id)
            if linked is None or linked.phone_number != phone:
                raise ValueError("A linked reminder cannot be reassigned to a different patient or phone.")
            patient_id = appointment.patient_id
        else:
            if patient_service.find_by_phone(db, phone) is not None:
                raise ValueError(
                    "This phone number already exists. Use the existing patient or check the number."
                )
            if appointment.stage == S.OPD and data.date_of_birth is None and data.age is None:
                raise ValueError("Age or date of birth is required to create the patient record.")
            patient, _created = patient_service.ensure_patient(
                db, phone=phone, name=name, date_of_birth=data.date_of_birth, age=data.age,
                language=language, stage=appointment.stage, user=data.updated_by,
            )
            if patient.call_opted_out or not patient.reminder_consent:
                raise ValueError("This patient has not consented to reminder calls.")
            patient_id = patient.id

        if appointment.patient_id is not None and patient_id != appointment.patient_id:
            raise ValueError("A linked reminder cannot be reassigned to a different patient or phone.")
        conflict = _open_reminder(db, patient_id, exclude_id=appointment.id)
        if conflict:
            raise ValueError(_open_conflict(conflict))
        if appointment.stage in S.EPISODE_STAGES:
            links = _stage_links(db, patient_id, appointment.stage)
            if (links["care_episode_id"] != appointment.care_episode_id
                    or links["surgery_plan_id"] != appointment.surgery_plan_id):
                raise ValueError("This reminder belongs to a different care episode or surgery plan.")

        appointment.patient_name = name
        appointment.phone = phone
        appointment.appointment_at = data.appointment_at
        appointment.scheduled_call_at = data.scheduled_call_at
        appointment.patient_age = (
            patient_service.age_from_dob(data.date_of_birth) if data.date_of_birth is not None else data.age)
        appointment.injury_details = (data.injury_details or "").strip() or None
        appointment.reminder_message = message
        appointment.language = language
        appointment.patient_id = patient_id
        appointment.updated_by = data.updated_by

        # A called reminder that is edited becomes callable again at the new time.
        if appointment.status != "pending":
            appointment.status = "pending"
            appointment.outcome = None
            appointment.next_attempt_at = None
            appointment.attempts = 0

        db.flush()
        return {"id": appointment.id, "status": appointment.status}


# ==================================================
# 6. DELETE / CANCEL — DELETE /appointments/{id}
# ==================================================

def delete_manual_appointment(appointment_id: int, hard: bool = False, updated_by: str | None = None) -> dict:
    """Default: soft-cancel (call history is kept). hard=true only if nothing was ever attempted."""
    with get_session() as db:
        appointment = db.scalar(
            select(Appointment).where(Appointment.id == appointment_id).with_for_update())
        if not appointment:
            raise HTTPException(status_code=404, detail="Appointment not found.")
        if appointment.status == "calling":
            raise HTTPException(status_code=409, detail="Call is in progress.")

        if hard:
            has_history = (
                appointment.attempts > 0
                or db.scalar(select(CallLog.id).where(CallLog.appointment_id == appointment_id).limit(1))
                or db.scalar(select(AppointmentAttempt.id)
                             .where(AppointmentAttempt.appointment_id == appointment_id).limit(1))
            )
            if has_history:
                raise HTTPException(
                    status_code=409,
                    detail="This appointment has call history, so it can only be cancelled, not deleted.")
            db.delete(appointment)
            return {"deleted": True, "id": appointment_id}

        appointment.status = "cancelled"
        appointment.updated_by = updated_by
        return {"cancelled": True, "id": appointment_id, "status": "cancelled"}


@router.put("/{appointment_id}", dependencies=[Depends(_require_key)])
async def update_appointment(appointment_id: int, data: ManualAppointment) -> dict:
    try:
        return await asyncio.to_thread(update_manual_appointment, appointment_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except IntegrityError:
        raise HTTPException(
            status_code=409,
            detail="An appointment with this phone and appointment time already exists.",
        )


@router.delete("/{appointment_id}", dependencies=[Depends(_require_key)])
async def delete_appointment(appointment_id: int, hard: bool = False, updated_by: str | None = None) -> dict:
    """Cancel (keeps history). ?hard=true deletes only an appointment that was never called."""
    return await asyncio.to_thread(delete_manual_appointment, appointment_id, hard, updated_by)
        
# ==================================================
# 7. EXCEL IMPORT — POST /appointments/import
# ==================================================

@router.post("/import", dependencies=[Depends(_require_key)])
async def import_sheet(file: UploadFile = File(...)) -> dict:
    """Upload the Excel sheet. Columns: name, phone, date, time (optional: language, consent)."""
    content = await file.read()
    try:
        return await asyncio.to_thread(appointment_service.import_excel, content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ==================================================
# 8. LIST REMINDERS — GET /appointments
# ==================================================

@router.get("", dependencies=[Depends(_require_key)])
async def list_appointments(status: str | None = None) -> list[dict]:
    return await asyncio.to_thread(appointment_service.list_appointments, status)

# ==================================================
# 9. CALL HISTORY — GET /appointments/{id}/calls
# ==================================================

def get_appointment_calls(appointment_id: int) -> list[dict]:
    """Return answered outbound calls and conversations for an appointment."""
    with get_session() as db:
        if not db.get(Appointment, appointment_id):
            raise HTTPException(status_code=404, detail="Appointment not found.")

        logs = list(db.scalars(
            select(CallLog)
            .where(
                CallLog.appointment_id == appointment_id,
                CallLog.direction == "outbound",
            )
            .order_by(CallLog.started_at.desc())
        ))

        call_ids = [log.call_id for log in logs]
        if not call_ids:
            return []

        summaries = {
            row.call_id: row.summary
            for row in db.scalars(
                select(CallSummary).where(CallSummary.call_id.in_(call_ids))
            )
        }

        attempt_outcomes = {
            row.provider_call_id: row.outcome
            for row in db.scalars(select(AppointmentAttempt).where(
                AppointmentAttempt.appointment_id == appointment_id,
                AppointmentAttempt.provider_call_id.in_(call_ids),
            ))
        }

        messages: dict[str, list[dict]] = {}
        for row in db.scalars(
            select(CallMessage)
            .where(CallMessage.call_id.in_(call_ids))
            .order_by(CallMessage.seq)
        ):
            messages.setdefault(row.call_id, []).append({
                "seq": row.seq,
                "role": row.role,
                "text": row.text,
                "text_en": row.text_en,
                "language": row.language,
            })

        return [
            {
                "call_id": log.call_id,
                "started_at": log.started_at.isoformat() if log.started_at else None,
                "ended_at": log.ended_at.isoformat() if log.ended_at else None,
                "summary": summaries.get(log.call_id),
                "attempt_outcome": attempt_outcomes.get(log.call_id),
                "messages": messages.get(log.call_id, []),
            }
            for log in logs
        ]


@router.get("/{appointment_id}/calls", dependencies=[Depends(_require_key)])
async def appointment_calls(appointment_id: int) -> list[dict]:
    return await asyncio.to_thread(get_appointment_calls, appointment_id)

# ==================================================
# 10. CALL NOW — POST /appointments/{id}/call-now
# ==================================================

@router.post("/{appointment_id}/call-now", dependencies=[Depends(_require_key)])
async def call_now(appointment_id: int) -> dict:
    """Place the reminder call immediately, ignoring the 24-hour window and calling hours. Use it for tests."""
    appointment = await asyncio.to_thread(appointment_service.claim_one, appointment_id)
    if not appointment:
        raise HTTPException(status_code=404, detail="Reminder not found, already calling, or patient consent is unavailable.")
    ok = await outbound_service.place_call(appointment)
    return {"appointment": appointment_id, "call_placed": ok}


# ==================================================
# 11. ATTEMPTS — GET /appointments/{id}/attempts
# ==================================================

@router.get("/{appointment_id}/attempts", dependencies=[Depends(_require_key)])
async def appointment_attempts(appointment_id: int) -> list[dict]:
    """Every reminder attempt with its provider call id, result and duration."""
    def load() -> list[dict]:
        with get_session() as db:
            if not db.get(Appointment, appointment_id):
                raise HTTPException(status_code=404, detail="Appointment not found.")
        return appointment_service.list_attempts(appointment_id)
    return await asyncio.to_thread(load)


# ==================================================
# 12. LINK PATIENT — POST /appointments/{id}/link-patient
# ==================================================

class LinkPatient(BaseModel):
    patient_id: int
    updated_by: str | None = Field(default=None, max_length=100)


def link_patient(appointment_id: int, patient_id: int, updated_by: str | None) -> dict:
    with get_session() as db:
        appointment = db.get(Appointment, appointment_id)
        patient = db.get(Patient, patient_id)
        if not appointment or not patient:
            raise HTTPException(status_code=404, detail="Appointment or patient not found.")
        if appointment.phone != patient.phone_number:
            raise HTTPException(status_code=409, detail="The phone number does not match this patient's number.")
        appointment.patient_id = patient.id
        appointment.updated_by = updated_by
        return {"id": appointment.id, "patient_id": patient.id}


@router.post("/{appointment_id}/link-patient", dependencies=[Depends(_require_key)])
async def link_appointment_patient(appointment_id: int, body: LinkPatient) -> dict:
    return await asyncio.to_thread(link_patient, appointment_id, body.patient_id, body.updated_by)
