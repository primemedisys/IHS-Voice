"""
app/services/shared/surgery_plans.py
────────────────────────────────────
The surgery plan of the patient's ACTIVE episode (one plan per episode).
The doctor/staff write it; the voice agent only reads it, and only after the caller is verified.
"""

from datetime import date

from sqlalchemy import select

from app.database import get_session
from app.domain import stages as S
from app.models.surgery_plan import SurgeryPlan
from app.services.shared.stages import StageError, active_episode

_TEXT_FIELDS = {"procedure_name": 200, "surgeon": 200, "hospital": 200, "notes": 4000}


def plan_dict(plan: SurgeryPlan) -> dict:
    return {
        "id": plan.id,
        "care_episode_id": plan.care_episode_id,
        "patient_id": plan.patient_id,
        "procedure_name": plan.procedure_name,
        "planned_date": plan.planned_date.isoformat() if plan.planned_date else None,
        "actual_date": plan.actual_date.isoformat() if plan.actual_date else None,
        "surgeon": plan.surgeon,
        "hospital": plan.hospital,
        "status": plan.status,
        "notes": plan.notes,
        "created_by": plan.created_by,
    }


def get_plan(patient_id: int) -> dict | None:
    """The plan of the active episode, or None (an OPD patient has none)."""
    with get_session() as db:
        episode = active_episode(db, patient_id)
        if not episode:
            return None
        plan = db.scalar(select(SurgeryPlan).where(SurgeryPlan.care_episode_id == episode.id))
        return plan_dict(plan) if plan else None


def upsert_plan(patient_id: int, fields: dict, user: str | None = None) -> dict:
    """Create or update the plan of the active episode. Only the fields given are changed.
    Raises StageError('no_episode') for an OPD patient: move them to pre-op first."""
    with get_session() as db:
        episode = active_episode(db, patient_id, lock=True)
        if not episode:
            raise StageError("no_episode", "Move the patient to pre-op before adding a surgery plan.")
        plan = db.scalar(select(SurgeryPlan).where(SurgeryPlan.care_episode_id == episode.id))

        clean: dict = {}
        for key, limit in _TEXT_FIELDS.items():
            if key in fields:
                value = (fields[key] or "").strip() if isinstance(fields[key], str) or fields[key] is None else None
                if value is None:
                    raise StageError("invalid", f"{key} must be text.")
                if len(value) > limit:
                    raise StageError("invalid", f"{key} is too long (max {limit} characters).")
                clean[key] = value or None
        for key in ("planned_date", "actual_date"):
            if key in fields:
                value = fields[key]
                if value is not None and not isinstance(value, date):
                    raise StageError("invalid", f"{key} must be a date.")
                clean[key] = value
        if "status" in fields:
            if fields["status"] not in S.PLAN_STATUSES:
                raise StageError("invalid", f"status must be one of: {', '.join(S.PLAN_STATUSES)}.")
            clean["status"] = fields["status"]

        if plan is None:
            if not clean.get("procedure_name"):
                raise StageError("invalid", "The procedure name is required.")
            plan = SurgeryPlan(care_episode_id=episode.id, patient_id=patient_id, created_by=user, **clean)
            db.add(plan)
        else:
            if "procedure_name" in clean and not clean["procedure_name"]:
                raise StageError("invalid", "The procedure name cannot be empty.")
            for key, value in clean.items():
                setattr(plan, key, value)
        db.flush()
        return plan_dict(plan)
