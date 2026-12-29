"""
app/services/shared/patient_admin.py
────────────────────────────────────
Staff-side patient list, profile and edits.
"""

import logging
from datetime import date

# from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy import (
    and_,
    exists as sql_exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.orm import aliased

from app.database import get_session
from app.domain import stages as S
from app.models.appointment import Appointment
from app.models.callback import Callback
from app.models.care_episode import CareEpisode
from app.models.patient import Patient
from app.models.caller import Caller
from app.models.opd_visit import OpdVisit
from app.services.shared.opd_visits import visit_row
from app.services.shared import care_episodes
from app.services.shared import instructions as instruction_service
from app.services.shared import patients as patient_service
from app.services.shared import surgery_plans
from app.services.shared.stages import StageError, stage_of

logger = logging.getLogger(__name__)


def _row(p: Patient) -> dict:
    dob = getattr(p, "date_of_birth", None)
    recorded = getattr(p, "age_recorded_on", None)
    age = patient_service.effective_age(p)
    return {
        "id": p.id,
        "full_name": p.full_name,
        "phone_number": p.phone_number,
        "location": getattr(p, "location", None),
        "date_of_birth": dob.isoformat() if isinstance(dob, date) else (dob or None),
        "age": age,
        "age_recorded_on": recorded.isoformat() if isinstance(recorded, date) else (recorded or None),
        "age_is_approx": dob is None and age is not None,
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


# def list_patients(q: str | None, limit: int, stage: str | None = None) -> list[dict]:
#     """Patients newest first, each with its current `stage`. `stage` filters (opd | pre_op | post_op)."""
#     if stage is not None and not S.is_stage(stage):
#         raise StageError("invalid_stage", f"Unknown stage '{stage}'.")
#     episode = aliased(CareEpisode)
#     current = func.coalesce(episode.stage, Patient.care_stage)
#     query = (
#         select(Patient, current)
#         .outerjoin(episode, and_(episode.patient_id == Patient.id, episode.status == S.EPISODE_ACTIVE))
#         .order_by(Patient.id.desc())
#         .limit(limit)
#     )
#     if stage:
#         query = query.where(current == stage)
#     if q and q.strip():
#         like = f"%{q.strip()}%"
#         query = query.where(or_(Patient.full_name.ilike(like), Patient.phone_number.ilike(like)))
#     with get_session() as db:
#         return [{**_row(p), "stage": value if S.is_stage(value) else S.OPD} for p, value in db.execute(query).all()]

def list_patients(q: str | None, limit: int, stage: str | None = None) -> list[dict]:
    """Patients newest first, each with its current stage."""
    if stage is not None and not S.is_stage(stage):
        raise StageError("invalid_stage", f"Unknown stage '{stage}'.")

    episode = aliased(CareEpisode)
    current = func.coalesce(episode.stage, Patient.care_stage)

    # open_caller_exists = exists(
    #     select(Caller.id).where(
    #         Caller.patient_id == Patient.id,
    #         Caller.status == "open",
    #     )
    # )
    
    open_caller_exists = sql_exists(
        select(Caller.id).where(
            Caller.patient_id == Patient.id,
            Caller.status == "open",
        )
    )

    query = (
        select(Patient, current)
        .outerjoin(
            episode,
            and_(
                episode.patient_id == Patient.id,
                episode.status == S.EPISODE_ACTIVE,
            ),
        )
        .where(or_(current != S.OPD, ~open_caller_exists))
        .order_by(Patient.id.desc())
        .limit(limit)
    )

    if stage:
        query = query.where(current == stage)

    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(
            or_(
                Patient.full_name.ilike(like),
                Patient.phone_number.ilike(like),
            )
        )

    with get_session() as db:
        rows = db.execute(query).all()
        ids = [patient.id for patient, _ in rows]
        latest_ids = (select(func.max(OpdVisit.id)).where(OpdVisit.patient_id.in_(ids))
                      .group_by(OpdVisit.patient_id))
        latest = {v.patient_id: v for v in db.scalars(select(OpdVisit).where(OpdVisit.id.in_(latest_ids)))} if ids else {}
        return [
            {**_row(p), "stage": value if S.is_stage(value) else S.OPD,
             "opd_visit_status": latest[p.id].status if p.id in latest else "untracked"}
            for p, value in rows
        ]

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
        visits = list(db.scalars(select(OpdVisit).where(OpdVisit.patient_id == patient_id)
                                 .order_by(OpdVisit.id.desc()).limit(100)))
        profile["opd_visits"] = [visit_row(visit) for visit in visits]
        profile["opd_visit_status"] = visits[0].status if visits else "untracked"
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

        today = date.today()
        incoming_age = fields.pop("age", None)
        dob_supplied = "date_of_birth" in fields
        new_dob = fields.pop("date_of_birth", None) if dob_supplied else None

        if isinstance(new_dob, date) and new_dob > today:
            raise ValueError("Date of birth cannot be in the future.")
        if incoming_age is not None:
            incoming_age = int(incoming_age)
            if not 0 <= incoming_age <= 120:
                raise ValueError("Age must be between 0 and 120.")

        for key, value in fields.items():
            setattr(patient, key, value)

        # DOB is optional. When added or changed, it is authoritative and age is recalculated.
        if dob_supplied:
            if new_dob is not None:
                patient.date_of_birth = new_dob
                patient_service.sync_age_from_dob(patient, today)
            else:
                current = patient_service.effective_age(patient, today)
                patient.date_of_birth = None
                if incoming_age is not None:
                    patient_service.capture_age(patient, incoming_age, today)
                elif current is not None:
                    patient_service.capture_age(patient, current, today)
        elif incoming_age is not None and patient.date_of_birth is None:
            patient_service.capture_age(patient, incoming_age, today)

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

def cancel_opd_registration(patient_id: int) -> dict:
    """Return an OPD patient to New Callers without deleting their patient record."""
    with get_session() as db:
        patient = db.scalar(
            select(Patient)
            .where(Patient.id == patient_id)
            .with_for_update()
        )

        if not patient:
            raise StageError("not_found", "Patient not found.")

        current_stage = stage_of(db, patient)

        if current_stage != S.OPD:
            raise StageError(
                "not_allowed",
                "Cancel OPD is only available for OPD patients.",
            )

        caller = db.scalar(
            select(Caller)
            .where(Caller.patient_id == patient_id)
            .with_for_update()
        )

        if not caller:
            raise StageError(
                "caller_not_found",
                "No linked caller record was found for this patient.",
            )

        caller.status = "open"
        db.flush()

        logger.info(
            "↩️ [OPD Cancel] Patient %s returned to New Callers",
            patient_id,
        )

        return {
            "patient_id": patient.id,
            "caller_id": caller.id,
            "caller_status": "open",
            "message": "Patient returned to New Callers.",
        }
