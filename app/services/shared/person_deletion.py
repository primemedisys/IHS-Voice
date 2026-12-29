"""Permanent removal of a patient or an unapproved caller and their linked records."""
from sqlalchemy import delete, or_, select, update

from app.database import get_session
from app.models import (
    Appointment, AppointmentAttempt, Callback, CallLog, CallMessage, CallSummary,
    Caller, CareEpisode, InboundInquiry, InstructionQuestion, Patient,
    PatientBooking, PatientBookingEvent, PatientInstruction, SurgeryPlan,
)


class DeletionConflict(ValueError):
    pass


class UnfinishedCallConflict(DeletionConflict):
    """A call log has no confirmed end time."""


def reconcile_patient_call_ends(patient_id: int) -> dict:
    """Update only end times independently confirmed by Plivo; never delete a person."""
    from app.config import settings
    from app.scripts.reconcile_patient_calls import reconcile_patient_calls
    from app.telephony.plivo.plivo_adapter import PlivoAdapter

    if settings.TELEPHONY_PROVIDER.lower() != "plivo":
        raise RuntimeError("Call-status reconciliation is only available for Plivo.")
    with PlivoAdapter()._rest() as client:
        return reconcile_patient_calls(patient_id, client, apply=True)


def delete_person_with_call_recheck(kind: str, person_id: int) -> bool:
    """Retry a patient deletion only after Plivo confirms unfinished call logs ended."""
    try:
        return delete_person(kind, person_id)
    except UnfinishedCallConflict as conflict:
        if kind != "patient":
            raise
        try:
            result = reconcile_patient_call_ends(person_id)
        except Exception as error:
            raise conflict from error
        if result.get("unresolved", 1):
            raise conflict
        # Reacquire locks and recheck every guard: a new call could have started.
        return delete_person(kind, person_id)


def delete_person(kind: str, person_id: int) -> bool:
    with get_session() as db:
        if kind == "patient":
            patient = db.scalar(select(Patient).where(Patient.id == person_id).with_for_update())
            if not patient:
                return False
            phone = patient.phone_number
            callers = list(db.scalars(select(Caller).where(
                or_(Caller.patient_id == patient.id, Caller.phone == phone)
            ).with_for_update()))
            if any(c.patient_id not in (None, patient.id) for c in callers):
                raise DeletionConflict("This number is linked to another patient; resolve the link first.")
        else:
            patient = None
            caller = db.scalar(select(Caller).where(Caller.id == person_id).with_for_update())
            if not caller:
                return False
            if caller.patient_id is not None or db.scalar(select(Patient.id).where(Patient.phone_number == caller.phone)):
                raise DeletionConflict("This caller is linked to a patient. Delete the patient instead.")
            phone, callers = caller.phone, [caller]

        caller_ids = [c.id for c in callers]
        patient_id = patient.id if patient else None
        appointment_filter = or_(Appointment.patient_id == patient_id, (Appointment.patient_id.is_(None) & (Appointment.phone == phone))) if patient else (Appointment.patient_id.is_(None) & (Appointment.phone == phone))
        appointments = list(db.scalars(select(Appointment).where(appointment_filter).with_for_update()))
        if any(a.status == "calling" for a in appointments):
            raise DeletionConflict("A reminder call is in progress. Try again after it ends.")
        appointment_ids = [a.id for a in appointments]
        log_filter = or_(CallLog.caller_id.in_(caller_ids), CallLog.patient_id == patient_id, (CallLog.patient_id.is_(None) & (CallLog.caller_phone == phone))) if patient else or_(CallLog.caller_id.in_(caller_ids), (CallLog.patient_id.is_(None) & (CallLog.caller_phone == phone)))
        logs = list(db.scalars(select(CallLog).where(log_filter).with_for_update()))
        # Validate ownership before any provider reconciliation can update a log.
        if any(
            (log.patient_id is not None and log.patient_id != patient_id)
            or (log.caller_id is not None and log.caller_id not in caller_ids)
            for log in logs
        ):
            raise DeletionConflict("A call record is linked to another person; resolve the link first.")
        if any(log.ended_at is None for log in logs):
            raise UnfinishedCallConflict("A call may still be in progress. Try again after it ends.")
        call_ids = {log.call_id for log in logs}
        call_ids.update(a.call_uuid for a in appointments if a.call_uuid)
        call_ids.update(db.scalars(select(Callback.call_id).where(or_(Callback.caller_id.in_(caller_ids), Callback.phone == phone))))
        call_ids.update(db.scalars(select(InboundInquiry.call_id).where(or_(InboundInquiry.caller_id.in_(caller_ids), InboundInquiry.patient_id == patient_id if patient else InboundInquiry.caller_id.in_(caller_ids), InboundInquiry.phone == phone))))
        call_ids.update(db.scalars(select(CallMessage.call_id).where(or_(CallMessage.caller_id.in_(caller_ids), CallMessage.phone == phone))))
        call_ids.discard(None)

        # A phone or call ID alone must never cause another person's data to be erased.
        for model, predicate in (
            (CallLog, or_(CallLog.caller_phone == phone, CallLog.call_id.in_(call_ids))),
            (InboundInquiry, or_(InboundInquiry.phone == phone, InboundInquiry.call_id.in_(call_ids))),
        ):
            for row in db.scalars(select(model).where(predicate)):
                if (row.patient_id is not None and row.patient_id != patient_id) or (row.caller_id is not None and row.caller_id not in caller_ids):
                    raise DeletionConflict("A call record is linked to another person; resolve the link first.")
        for model in (Callback, CallMessage):
            for row in db.scalars(select(model).where(or_(model.phone == phone, model.call_id.in_(call_ids)))):
                if row.caller_id is not None and row.caller_id not in caller_ids:
                    raise DeletionConflict("A call record is linked to another person; resolve the link first.")
        if db.scalar(select(Appointment.id).where(Appointment.phone == phone, Appointment.patient_id.is_not(None), Appointment.patient_id != patient_id if patient else Appointment.patient_id.is_not(None))):
            raise DeletionConflict("A reminder is linked to another patient; resolve the link first.")

        callback_filter = or_(Callback.caller_id.in_(caller_ids), Callback.phone == phone, Callback.call_id.in_(call_ids))
        callback_ids = list(db.scalars(select(Callback.id).where(callback_filter)))
        # Refuse to delete a callback used by a different patient's booking.
        if db.scalar(select(PatientBooking.id).where(PatientBooking.source_callback_id.in_(callback_ids), PatientBooking.patient_id != patient_id if patient else PatientBooking.id.is_not(None))):
            raise DeletionConflict("A linked callback belongs to another patient's booking.")
        booking_ids = list(db.scalars(select(PatientBooking.id).where(PatientBooking.patient_id == patient_id))) if patient else []
        db.execute(delete(PatientBookingEvent).where(PatientBookingEvent.booking_id.in_(booking_ids)))
        db.execute(delete(PatientBooking).where(PatientBooking.id.in_(booking_ids)))
        db.execute(delete(AppointmentAttempt).where(or_(AppointmentAttempt.appointment_id.in_(appointment_ids), AppointmentAttempt.provider_call_id.in_(call_ids))))
        db.execute(delete(CallMessage).where(or_(CallMessage.caller_id.in_(caller_ids), CallMessage.phone == phone, CallMessage.call_id.in_(call_ids))))
        db.execute(delete(CallSummary).where(CallSummary.call_id.in_(call_ids)))
        db.execute(delete(InboundInquiry).where(or_(InboundInquiry.caller_id.in_(caller_ids), InboundInquiry.call_id.in_(call_ids))))
        db.execute(delete(CallLog).where(log_filter))
        db.execute(delete(Callback).where(callback_filter))
        db.execute(delete(Appointment).where(Appointment.id.in_(appointment_ids)))
        if patient:
            instruction_ids = select(PatientInstruction.id).where(PatientInstruction.patient_id == patient_id)
            question_filter = or_(InstructionQuestion.patient_id == patient_id, InstructionQuestion.instruction_id.in_(instruction_ids))
            # Break self-references before deleting version histories.
            question_ids = list(db.scalars(select(InstructionQuestion.id).where(question_filter)))
            instruction_id_list = list(db.scalars(instruction_ids))
            db.execute(update(InstructionQuestion).where(InstructionQuestion.id.in_(question_ids)).values(supersedes_id=None))
            db.execute(delete(InstructionQuestion).where(InstructionQuestion.id.in_(question_ids)))
            db.execute(update(PatientInstruction).where(PatientInstruction.id.in_(instruction_id_list)).values(supersedes_id=None))
            db.execute(delete(PatientInstruction).where(PatientInstruction.id.in_(instruction_id_list)))
            db.execute(delete(SurgeryPlan).where(SurgeryPlan.patient_id == patient_id))
            db.execute(delete(CareEpisode).where(CareEpisode.patient_id == patient_id))
        db.execute(delete(Caller).where(Caller.id.in_(caller_ids)))
        if patient:
            db.execute(delete(Patient).where(Patient.id == patient_id))
        return True
