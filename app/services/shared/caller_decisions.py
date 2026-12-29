import logging
from datetime import date

from sqlalchemy import delete, or_, select, text, update

from app.database import get_session
from app.models.appointment import Appointment
from app.models.call_logs import CallLog
from app.models.call_message import CallMessage
from app.models.call_summary import CallSummary
from app.models.callback import Callback
from app.models.caller import Caller
from app.models.inbound_inquiry import InboundInquiry
from app.models.patient import Patient
from app.services.shared import patients as patient_service

logger = logging.getLogger(__name__)


def _parse_dob(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def approve_caller(
    caller_id: int,
    name: str | None = None,
    date_of_birth: date | None = None,
    preferred_language: str | None = None,
    updated_by: str | None = None,
    age: int | None = None,
    location: str | None = None,
) -> dict | None:
    """Approve the person, create/link ONE patient, and link that phone's appointments.
    Staff may correct the name / DOB / age first. A patient needs an age OR a DOB, so the bot
    can verify them on the next call (DOB alone is enough: age is calculated from it)."""
    with get_session() as db:
        caller = db.get(Caller, caller_id)
        if not caller:
            return None

        if name and name.strip():
            caller.name = name.strip()
        if location is not None:
            caller.location = location.strip()[:200] or None
        if date_of_birth:
            caller.date_of_birth = date_of_birth.isoformat()
        if age is not None:
            if not 0 <= int(age) <= 120:
                raise ValueError("Age must be between 0 and 120.")
            caller.age = int(age)
            caller.age_recorded_on = date.today()

        dob = _parse_dob(caller.date_of_birth)
        age_recorded_on = caller.age_recorded_on or date.today()
        effective_age = None
        if dob is not None:
            effective_age = patient_service.age_from_dob(dob)
        elif caller.age is not None:
            effective_age = max(0, int(caller.age) + (date.today().year - age_recorded_on.year))

        patient = db.scalar(select(Patient).where(Patient.phone_number == caller.phone))
        patient_created = False

        # A patient needs an age or a DOB, otherwise the bot could never verify them on the next call.
        if patient is None and (dob is not None or effective_age is not None):
            patient = Patient(
                full_name=caller.name or "Unknown",
                phone_number=caller.phone,
                location=caller.location,
                date_of_birth=dob,
                preferred_language=preferred_language,
                updated_by=updated_by,
            )
            if dob is not None:
                patient_service.sync_age_from_dob(patient)
            else:
                patient_service.capture_age(patient, effective_age, age_recorded_on)
            db.add(patient)
            db.flush()
            from app.services.shared.opd_visits import start_initial_visit
            start_initial_visit(db, patient.id, updated_by)
            patient_created = True
        elif patient is not None:
            if caller.location and not patient.location:
                patient.location = caller.location
            if preferred_language and not patient.preferred_language:
                patient.preferred_language = preferred_language   # an existing patient's identity is never overwritten here
            # Fill a missing identity detail (approved callers from before age verification may have neither).
            if dob is not None and patient.date_of_birth is None and patient.age is None:
                patient.date_of_birth = dob
                patient_service.sync_age_from_dob(patient)
            elif dob is not None and patient.date_of_birth is None:
                patient.date_of_birth = dob
                patient_service.sync_age_from_dob(patient)
            elif effective_age is not None and patient.date_of_birth is None and patient.age is None:
                patient_service.capture_age(patient, effective_age, age_recorded_on)

        appointments_linked = 0
        if patient is not None:
            latest_summary = db.scalar(
                select(CallSummary.summary)
                .join(CallLog, CallLog.call_id == CallSummary.call_id)
                .where(CallLog.caller_id == caller.id)
                .order_by(CallSummary.created_at.desc())
                .limit(1)
            )
            patient.summary = latest_summary or patient.summary
            patient.first_call_at = caller.first_call_at
            patient.last_call_at = caller.last_call_at
            caller.patient_id = patient.id

            linked = db.execute(
                update(Appointment)
                .where(Appointment.patient_id.is_(None), Appointment.phone == patient.phone_number)
                .values(patient_id=patient.id)
            )
            appointments_linked = linked.rowcount or 0

        caller.status = "approved"
        db.execute(
            update(Callback)
            # Approving a patient must not silently complete their booking request.
            .where(Callback.caller_id == caller.id, Callback.status == "pending",
                   or_(Callback.reason.is_(None), Callback.reason != "appointment_request"))
            .values(status="approved")
        )
        return {
            "caller_id": caller.id,
            "status": "approved",
            "patient_id": patient.id if patient else None,
            "patient_created": patient_created,
            "appointments_linked": appointments_linked,
            "note": None if patient else "No patient record yet: the age or date of birth is missing.",
        }


def decline_caller(caller_id: int, purge_transcripts: bool = True) -> dict | None:
    """Mark the person declined and remove their personal data. The phone number and call counters stay."""
    with get_session() as db:
        caller = db.get(Caller, caller_id)
        if not caller:
            return None
        if caller.patient_id is not None:
            raise ValueError("This person is already a patient, so they cannot be declined here.")

        call_ids = set(db.scalars(select(CallLog.call_id).where(CallLog.caller_id == caller.id)))
        call_ids |= set(db.scalars(select(InboundInquiry.call_id).where(InboundInquiry.caller_id == caller.id)))
        call_ids |= set(db.scalars(select(Callback.call_id).where(Callback.caller_id == caller.id)))

        # 1) blank the personal fields (callbacks.issue cannot be NULL, so it gets a marker)
        db.execute(update(CallLog).where(CallLog.caller_id == caller.id).values(assistant_notes=None))
        db.execute(
            update(InboundInquiry).where(InboundInquiry.caller_id == caller.id).values(
                name=None, location=None, date_of_birth=None, age=None, age_recorded_on=None, condition=None,
                symptoms=None, started_when=None, severity=None, prior_treatment=None,
                summary=None, preferred_slot_text=None,
            )
        )
        db.execute(
            update(Callback).where(Callback.caller_id == caller.id).values(
                name=None, date_of_birth=None, age=None, age_recorded_on=None,
                issue="[removed]", preferred_slot=None, status="declined",
            )
        )

        # 2) remove the conversation: our table, the summaries, and LangGraph's own copy
        if purge_transcripts and call_ids:
            ids = sorted(call_ids)
            db.execute(delete(CallMessage).where(CallMessage.caller_id == caller.id))
            db.execute(delete(CallSummary).where(CallSummary.call_id.in_(ids)))
            for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                db.execute(text(f"DELETE FROM {table} WHERE thread_id = ANY(CAST(:ids AS text[]))"), {"ids": ids})

        caller.status = "declined"
        caller.name = None
        caller.location = None
        caller.date_of_birth = None
        caller.age = None
        caller.age_recorded_on = None
        return {"caller_id": caller.id, "status": "declined", "calls_cleaned": len(call_ids)}
