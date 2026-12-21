"""
app/services/shared/patient_admin.py
────────────────────────────────────
Staff-side patient list, profile and edits.
"""

import logging
from datetime import date

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import aliased

from app.database import get_session
from app.domain import stages as S
from app.models.appointment import Appointment
from app.models.callback import Callback
from app.models.care_episode import CareEpisode
from app.models.patient import Patient
from app.services.shared import care_episodes
from app.services.shared import instructions as instruction_service
from app.services.shared import patients as patient_service
from app.services.shared import surgery_plans
from app.services.shared.stages import StageError, stage_of

logger = logging.getLogger(__name__)


def _row(p: Patient) -> dict:
    return {
        "id": p.id,
        "full_name": p.full_name,
        "phone_number": p.phone_number,
        "date_of_birth": p.date_of_birth.isoformat() if p.date_of_birth else None,
        "preferred_language": p.preferred_language,
        "call_opted_out": p.call_opted_out,
        "reminder_consent": p.reminder_consent,
        "care_stage": p.care_stage,
        "notes": p.notes,
        "summary": p.summary,
        "updated_by": p.updated_by,
    }


def exists(patient_id: int) -> bool:
    with get_session() as db:
        return db.get(Patient, patient_id) is not None


def list_patients(q: str | None, limit: int, stage: str | None = None) -> list[dict]:
    """Patients newest first, each with its current `stage`. `stage` filters (opd | pre_op | post_op)."""
    if stage is not None and not S.is_stage(stage):
        raise StageError("invalid_stage", f"Unknown stage '{stage}'.")
    episode = aliased(CareEpisode)
    current = func.coalesce(episode.stage, Patient.care_stage)
    query = (
        select(Patient, current)
        .outerjoin(episode, and_(episode.patient_id == Patient.id, episode.status == S.EPISODE_ACTIVE))
        .order_by(Patient.id.desc())
        .limit(limit)
    )
    if stage:
        query = query.where(current == stage)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(or_(Patient.full_name.ilike(like), Patient.phone_number.ilike(like)))
    with get_session() as db:
        return [{**_row(p), "stage": value if S.is_stage(value) else S.OPD} for p, value in db.execute(query).all()]


def get_profile(patient_id: int, stage: str | None = None) -> dict | None:
    """The patient, their stage, episode and surgery plan, their reminders, and ALL versions of the
    instructions and Q&A of ONE stage (staff view). `stage` defaults to the patient's current stage."""
    if stage is not None and not S.is_stage(stage):
        raise StageError("invalid_stage", f"Unknown stage '{stage}'.")
    with get_session() as db:
        patient = db.get(Patient, patient_id)
        if not patient:
            return None
        current_stage = stage_of(db, patient)
        view_stage = stage or current_stage
        profile = _row(patient)
        profile["stage"] = current_stage
        profile["view_stage"] = view_stage
        profile["appointments"] = [
            {
                "id": a.id,
                "appointment_at": a.appointment_at.isoformat(),
                "scheduled_call_at": a.scheduled_call_at.isoformat() if a.scheduled_call_at else None,
                "status": a.status,
                "outcome": a.outcome,
                "attempts": a.attempts,
                "stage": a.stage,
                "care_episode_id": a.care_episode_id,
            }
            for a in db.scalars(
                select(Appointment).where(Appointment.patient_id == patient_id)
                .order_by(Appointment.appointment_at.desc())
            )
        ]
        # Everything the patient reported to the voice agent (post-op concerns become callbacks).
        profile["concerns"] = [
            {
                "id": c.id,
                "call_id": c.call_id,
                "issue": c.issue,
                "urgency": c.urgency,
                "status": c.status,
                "reason": c.reason,
                "preferred_slot": c.preferred_slot,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in db.scalars(
                select(Callback).where(Callback.phone == patient.phone_number)
                .order_by(Callback.created_at.desc()).limit(20)
            )
        ]
    profile["instructions"] = instruction_service.list_instructions(patient_id, view_stage)
    profile["questions"] = instruction_service.list_questions(patient_id, view_stage)
    profile["episode"] = care_episodes.get_active_episode(patient_id)
    profile["episodes"] = care_episodes.list_episodes(patient_id)          # the whole history
    profile["surgery_plan"] = surgery_plans.get_plan(patient_id)
    return profile


_SKIP_IF_NONE = ("full_name", "phone_number", "call_opted_out", "reminder_consent")


def update_patient(patient_id: int, fields: dict, updated_by: str | None) -> dict | None:
    """Edit contact/basic info. Pending reminders follow a changed name or phone. Raises ValueError on bad input."""
    fields = {k: v for k, v in fields.items() if not (v is None and k in _SKIP_IF_NONE)}
    if "reminder_consent" in fields:
        if "call_opted_out" in fields and fields["call_opted_out"] == fields["reminder_consent"]:
            raise ValueError("Conflicting reminder consent settings.")
        fields["call_opted_out"] = not fields["reminder_consent"]
    elif "call_opted_out" in fields:
        # Older clients can still update the same single permission.
        fields["reminder_consent"] = not fields["call_opted_out"]
    with get_session() as db:
        patient = db.get(Patient, patient_id)
        if not patient:
            return None

        if "phone_number" in fields:
            phone = patient_service.normalize_phone(fields["phone_number"])
            if not (phone.startswith("+") and phone[1:].isdigit() and len(phone) >= 11):
                raise ValueError("Invalid phone number.")
            clash = db.scalar(select(Patient.id).where(Patient.phone_number == phone, Patient.id != patient_id))
            if clash:
                raise ValueError("Another patient already uses this phone number.")
            fields["phone_number"] = phone

        if "full_name" in fields:
            fields["full_name"] = fields["full_name"].strip()
            if not fields["full_name"]:
                raise ValueError("Name cannot be empty.")

        if isinstance(fields.get("date_of_birth"), date) and fields["date_of_birth"] > date.today():
            raise ValueError("Date of birth cannot be in the future.")

        for key, value in fields.items():
            setattr(patient, key, value)
        patient.updated_by = updated_by

        # Reminders that have not been called yet must use the new details.
        snapshot = {}
        if "full_name" in fields:
            snapshot["patient_name"] = patient.full_name
        if "phone_number" in fields:
            snapshot["phone"] = patient.phone_number
        if snapshot:
            db.execute(
                update(Appointment)
                .where(Appointment.patient_id == patient_id, Appointment.status == "pending")
                .values(**snapshot)
            )
        db.flush()
        return _row(patient)
