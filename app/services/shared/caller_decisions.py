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
) -> dict | None:
    """Approve the person, create/link ONE patient, and link that phone's appointments.
    Staff may correct the name / date of birth first (needed when the caller never gave a DOB)."""
    with get_session() as db:
        caller = db.get(Caller, caller_id)
        if not caller:
            return None

        if name and name.strip():
            caller.name = name.strip()
        if date_of_birth:
            caller.date_of_birth = date_of_birth.isoformat()

        dob = _parse_dob(caller.date_of_birth)
        patient = db.scalar(select(Patient).where(Patient.phone_number == caller.phone))
        patient_created = False

        # A patient needs a date of birth, otherwise the bot could never verify them on the next call.
        if patient is None and dob is not None:
            patient = Patient(
                full_name=caller.name or "Unknown",
                phone_number=caller.phone,
                date_of_birth=dob,
                preferred_language=preferred_language,
                updated_by=updated_by,
            )
            db.add(patient)
            db.flush()
            patient_created = True
        elif patient is not None and preferred_language and not patient.preferred_language:
            patient.preferred_language = preferred_language   # an existing patient's identity is never overwritten here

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
            "note": None if patient else "No patient record yet: the date of birth is missing.",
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
        db.execute(
            update(InboundInquiry).where(InboundInquiry.caller_id == caller.id).values(
                name=None, date_of_birth=None, condition=None, symptoms=None, started_when=None,
                severity=None, prior_treatment=None, summary=None, preferred_slot_text=None,
            )
        )
        db.execute(
            update(Callback).where(Callback.caller_id == caller.id).values(
                name=None, date_of_birth=None, issue="[removed]", preferred_slot=None, status="declined",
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
        caller.date_of_birth = None
        return {"caller_id": caller.id, "status": "declined", "calls_cleaned": len(call_ids)}
