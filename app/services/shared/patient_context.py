"""
app/services/shared/patient_context.py
──────────────────────────────────────
Builds the minimum per-call context for the AI.
Not verified -> only name + language (no stage, no instructions, no appointment, no surgery plan).
Verified     -> only the data of the patient's CURRENT stage (opd / pre_op / post_op).
"""

from datetime import datetime, timezone

from sqlalchemy import select

from app.database import get_session
from app.domain import stages as S
from app.models.appointment import Appointment
from app.models.patient import Patient
from app.models.patient_booking import PatientBooking
from app.services.shared import instructions as instruction_service
from app.services.shared import surgery_plans
from app.services.shared.stages import stage_of


def next_appointment(patient_id: int | None, stage: str | None = None) -> dict | None:
    """The patient's next staff-confirmed booking, not a reminder-call record."""
    if not patient_id:
        return None
    now = datetime.now(timezone.utc)
    query = select(PatientBooking).where(
        PatientBooking.patient_id == patient_id,
        PatientBooking.appointment_at > now,
        PatientBooking.status == "confirmed",
    )
    if stage:
        query = query.where(PatientBooking.stage == stage)
    with get_session() as db:
        appointment = db.scalar(query.order_by(PatientBooking.appointment_at).limit(1))
        return {"appointment_at": appointment.appointment_at, "stage": appointment.stage} if appointment else None


def build_opd_context(patient_id: int | None, verified: bool) -> dict:
    """Context for the voice agent. (The name is kept from Stage 1; it is stage-aware now.)"""
    if not patient_id:
        return {}
    with get_session() as db:
        patient = db.get(Patient, patient_id)
        if not patient:
            return {}
        stage = stage_of(db, patient)
        context = {
            "patient_id": patient.id,
            "name": patient.full_name,
            "language": patient.preferred_language,
            "verified": verified,
        }
    if not verified:
        return context

    context["stage"] = stage
    context["instructions"] = instruction_service.get_approved_instructions(patient_id, stage)
    context["questions"] = instruction_service.get_approved_questions(patient_id, stage)
    context["appointment"] = next_appointment(patient_id, stage)
    if stage in S.EPISODE_STAGES:
        context["surgery_plan"] = surgery_plans.get_plan(patient_id)
    return context


build_patient_context = build_opd_context


def link_appointment(appointment_id: int, patient_id: int, user: str | None = None) -> bool:
    with get_session() as db:
        appointment = db.get(Appointment, appointment_id)
        patient = db.get(Patient, patient_id)
        if not appointment or not patient:
            return False
        appointment.patient_id = patient.id
        appointment.updated_by = user
        return True
