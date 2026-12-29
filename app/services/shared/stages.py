"""
app/services/shared/stages.py
─────────────────────────────
The single source of truth for "which stage is this patient in?".

  resolve_patient_stage(patient_id)  -> 'opd' | 'pre_op' | 'post_op'
  move_patient_stage(patient_id, to_stage, user)  -> moves the patient in ONE transaction

The stage comes from the patient's active care episode (else patients.care_stage, default 'opd').
It is never inferred from what a caller says. Only staff move patients.
A move either fully happens or does not happen at all (a failure leaves the old state untouched).
"""

import logging
from datetime import date, datetime, timezone

from sqlalchemy import select

from app.database import get_session
from app.domain import stages as S
from app.models.care_episode import CareEpisode
from app.models.patient import Patient
from app.models.surgery_plan import SurgeryPlan

logger = logging.getLogger(__name__)


class StageError(ValueError):
    """A stage rule was broken. `code` is a short machine-readable reason for the API/UI."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def active_episode(db, patient_id: int, lock: bool = False) -> CareEpisode | None:
    query = select(CareEpisode).where(
        CareEpisode.patient_id == patient_id, CareEpisode.status == S.EPISODE_ACTIVE
    )
    if lock:
        query = query.with_for_update()
    return db.scalar(query)


def stage_of(db, patient: Patient) -> str:
    """Stage of an already loaded patient: the active episode wins, else the stored care_stage."""
    episode = active_episode(db, patient.id)
    if episode:
        return episode.stage
    return patient.care_stage if S.is_stage(patient.care_stage) else S.OPD


def resolve_patient_stage(patient_id: int) -> str:
    with get_session() as db:
        patient = db.get(Patient, patient_id)
        if not patient:
            raise StageError("not_found", "Patient not found.")
        return stage_of(db, patient)


def check_consistency(patient_id: int) -> list[str]:
    """Problems between patients.care_stage and the episodes (empty list = consistent)."""
    problems: list[str] = []
    with get_session() as db:
        patient = db.get(Patient, patient_id)
        if not patient:
            return ["patient not found"]
        episodes = list(db.scalars(select(CareEpisode).where(
            CareEpisode.patient_id == patient_id, CareEpisode.status == S.EPISODE_ACTIVE)))
        if len(episodes) > 1:
            problems.append(f"{len(episodes)} active episodes")
        expected = episodes[0].stage if episodes else S.OPD
        if patient.care_stage != expected:
            problems.append(f"care_stage is '{patient.care_stage}' but the episodes say '{expected}'")
    return problems


def _plan_of(db, episode_id: int) -> SurgeryPlan | None:
    return db.scalar(select(SurgeryPlan).where(SurgeryPlan.care_episode_id == episode_id))


def move_patient_stage(patient_id: int, to_stage: str, user: str | None = None,
                       actual_date: date | None = None) -> dict:
    """Move a patient to another stage, atomically. Raises StageError when the move is not allowed.

      opd    -> pre_op   opens a pre-op episode
      pre_op -> post_op  needs a surgery plan with a date; closes the pre-op episode (completed),
                         opens a post-op episode and gives it its own copy of the plan.
                         `actual_date` records the day the surgery really happened (defaults to the
                         planned date).
      pre_op -> opd      surgery cancelled: the pre-op episode and its plan are closed as 'cancelled'
      post_op            is the end of the journey
    Old episodes, plans, instructions and call history are never deleted.
    """
    if to_stage not in S.ALL_STAGES:
        raise StageError("invalid_stage", f"Unknown stage '{to_stage}'.")
    if actual_date is not None:
        if to_stage != S.POST_OP:
            raise StageError("invalid", "The actual surgery date only applies when moving to post-op.")
        if not isinstance(actual_date, date) or actual_date > _now().date():
            raise StageError("invalid", "The actual surgery date must be a past or present date.")

    with get_session() as db:
        # the lock makes two simultaneous moves of the same patient run one after the other
        patient = db.scalar(select(Patient).where(Patient.id == patient_id).with_for_update())
        if not patient:
            raise StageError("not_found", "Patient not found.")

        current = stage_of(db, patient)
        if current == to_stage:
            raise StageError("already_there", f"The patient is already in {S.LABELS[to_stage]}.")
        if not S.can_move(current, to_stage):
            raise StageError("not_allowed", f"A patient cannot move from {S.LABELS[current]} to {S.LABELS[to_stage]}.")

        old = active_episode(db, patient.id, lock=True)
        now = _now()
        new_episode_id = None

        if to_stage == S.PRE_OP:
            episode = CareEpisode(patient_id=patient.id, stage=S.PRE_OP, status=S.EPISODE_ACTIVE, created_by=user)
            db.add(episode)
            db.flush()
            new_episode_id = episode.id

        elif to_stage == S.POST_OP:
            plan = _plan_of(db, old.id) if old else None
            if plan is None or (plan.planned_date is None and plan.actual_date is None):
                raise StageError("plan_required", "Add a surgery plan with a date before moving to post-op.")
            if plan.status == S.PLAN_CANCELLED:
                raise StageError("plan_cancelled", "The surgery plan is cancelled, so the patient cannot move to post-op.")

            if actual_date is not None:
                plan.actual_date = actual_date
            actual = plan.actual_date or plan.planned_date
            plan.actual_date = actual
            plan.status = S.PLAN_COMPLETED
            old.status = S.EPISODE_COMPLETED
            old.ended_at = now
            db.flush()                        # free the one-active-episode slot before opening the next one

            episode = CareEpisode(patient_id=patient.id, stage=S.POST_OP, status=S.EPISODE_ACTIVE, created_by=user)
            db.add(episode)
            db.flush()
            db.add(SurgeryPlan(                # the post-op episode keeps its own copy; the pre-op plan stays as history
                care_episode_id=episode.id, patient_id=patient.id, procedure_name=plan.procedure_name,
                planned_date=plan.planned_date, actual_date=actual, surgeon=plan.surgeon, hospital=plan.hospital,
                status=S.PLAN_COMPLETED, notes=plan.notes, created_by=user,
            ))
            new_episode_id = episode.id

        else:                                   # back to opd: the surgery was cancelled
            if old:
                plan = _plan_of(db, old.id)
                if plan and plan.status != S.PLAN_COMPLETED:
                    plan.status = S.PLAN_CANCELLED
                old.status = S.EPISODE_CANCELLED
                old.ended_at = now

        patient.care_stage = to_stage
        patient.updated_by = user
        db.flush()
        logger.info("🔀 [Stage] patient %s: %s -> %s", patient.id, current, to_stage)
        return {"patient_id": patient.id, "from_stage": current, "to_stage": to_stage, "episode_id": new_episode_id}
