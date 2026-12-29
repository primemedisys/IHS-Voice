"""Confirmed clinic visits; reminder-call records remain independent."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError

from app.database import get_session
from app.domain import stages as S
from app.models.appointment import Appointment
from app.models.callback import Callback
from app.models.caller import Caller
from app.models.inbound_inquiry import InboundInquiry
from app.models.patient import Patient
from app.models.patient_booking import PatientBooking, PatientBookingEvent
from app.services.shared.patients import normalize_phone
from app.services.shared.stages import stage_of


class BookingError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _date(value: datetime) -> datetime:
    if not value or value.utcoffset() is None:
        raise BookingError("Appointment date and time must include a timezone.")
    value = value.astimezone(timezone.utc)
    if value <= datetime.now(timezone.utc):
        raise BookingError("Appointment date and time must be in the future.")
    return value


def _row(booking: PatientBooking) -> dict:
    return {
        "id": booking.id, "patient_id": booking.patient_id, "stage": booking.stage,
        "source_callback_id": booking.source_callback_id,
        "appointment_at": booking.appointment_at.isoformat(), "status": booking.status,
        "created_by": booking.created_by, "updated_by": booking.updated_by,
        "created_at": booking.created_at.isoformat() if booking.created_at else None,
        "updated_at": booking.updated_at.isoformat() if booking.updated_at else None,
    }


def _event(db, booking, action, actor, previous_at=None, previous_status=None):
    db.add(PatientBookingEvent(
        booking_id=booking.id, action=action, actor=actor,
        previous_at=previous_at, appointment_at=booking.appointment_at,
        previous_status=previous_status, status=booking.status,
    ))


def _check_reminders(db, booking):
    """Do not change a booked visit while a matching reminder may still call."""
    reminder = db.scalar(select(Appointment.id).where(
        Appointment.patient_id == booking.patient_id,
        Appointment.appointment_at == booking.appointment_at,
        Appointment.status.in_(("pending", "calling", "expired")),
    ).limit(1))
    if reminder:
        raise BookingError(
            "A reminder is still active for this appointment. Wait for any call to finish, then cancel the reminder before changing the appointment.",
            409,
        )


def list_bookings(patient_id: int) -> list[dict]:
    with get_session() as db:
        if not db.get(Patient, patient_id):
            raise BookingError("Patient not found.", 404)
        return [_row(row) for row in db.scalars(
            select(PatientBooking).where(PatientBooking.patient_id == patient_id)
            .order_by(PatientBooking.appointment_at.desc(), PatientBooking.id.desc())
        )]


def list_requests(patient_id: int) -> list[dict]:
    """Pending appointment callbacks, not confirmed bookings."""
    with get_session() as db:
        patient = db.get(Patient, patient_id)
        if not patient:
            raise BookingError("Patient not found.", 404)
        return [{
            "id": row.id, "preferred_slot": row.preferred_slot,
            "preferred_slot_en": _preferred_slot_en(inquiry),
            "created_at": row.created_at.isoformat() if row.created_at else None,
        } for row, inquiry in db.execute(select(Callback, InboundInquiry)
        .outerjoin(Caller, Callback.caller_id == Caller.id)
        .outerjoin(InboundInquiry, Callback.call_id == InboundInquiry.call_id).where(
            or_(Caller.patient_id == patient_id,
                and_(Caller.patient_id.is_(None), Callback.phone == patient.phone_number)),
            Callback.reason == "appointment_request",
            Callback.status == "pending",
        ).order_by(Callback.created_at.desc(), Callback.id.desc()).limit(100)).all()]


def _preferred_slot_en(inquiry: InboundInquiry | None) -> str | None:
    """Format only the date/time actually stored for this request."""
    if inquiry is None:
        return None
    from app.agent.booking.flow import BUCKETS, Slot, describe_slot

    value = inquiry.preferred_time
    hhmm = None
    bucket = None
    if value in BUCKETS:
        bucket = value
    elif value:
        try:
            hour, minute = value.split(":")
            if len(hour) == 2 and len(minute) == 2 and 0 <= int(hour) < 24 and 0 <= int(minute) < 60:
                hhmm = value
        except (ValueError, AttributeError):
            pass
        if hhmm is None:
            return None
    return describe_slot(Slot(day=inquiry.preferred_date, hhmm=hhmm, bucket=bucket), "en") or None


def _insert_booking(db, patient: Patient, when: datetime, stage: str | None, actor: str | None,
                    source_callback_id: int | None) -> dict:
    stage = stage or stage_of(db, patient)
    if not S.is_stage(stage):
        raise BookingError("Invalid patient stage.")
    request = None
    if source_callback_id is not None:
        request = db.scalar(select(Callback).where(Callback.id == source_callback_id).with_for_update())
        caller = db.get(Caller, request.caller_id) if request and request.caller_id else None
        belongs = bool(request and (
            caller.patient_id == patient.id if caller and caller.patient_id is not None
            else request.phone == patient.phone_number
        ))
        if (not belongs or request.status != "pending" or request.reason != "appointment_request"):
            raise BookingError("This patient does not have that pending appointment request.", 409)
    booking = PatientBooking(
        patient_id=patient.id, stage=stage, appointment_at=when, status="confirmed",
        created_by=actor, updated_by=actor, source_callback_id=source_callback_id,
    )
    db.add(booking)
    db.flush()
    _event(db, booking, "created", actor)
    if request is not None:
        request.status = "approved"  # completed only after the confirmed booking is saved
    db.flush()
    return _row(booking)


def create_booking(patient_id: int, when: datetime, stage: str | None, actor: str | None,
                   source_callback_id: int | None = None) -> dict:
    when = _date(when)
    try:
        with get_session() as db:
            patient = db.get(Patient, patient_id)
            if not patient:
                raise BookingError("Patient not found.", 404)
            return _insert_booking(db, patient, when, stage, actor, source_callback_id)
    except IntegrityError as exc:
        raise BookingError("This appointment time is already booked. Choose another time.", 409) from exc


def list_bookings_range(start: datetime, end: datetime) -> list[dict]:
    """Every booking whose appointment falls in [start, end), with patient name and phone."""
    if not start or not end or start.utcoffset() is None or end.utcoffset() is None:
        raise BookingError("Start and end must include a timezone.")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if end <= start:
        raise BookingError("End must be after start.")
    if end - start > timedelta(days=62):
        raise BookingError("Date range is too large (maximum 62 days).")
    with get_session() as db:
        rows = db.execute(
            select(PatientBooking, Patient)
            .join(Patient, Patient.id == PatientBooking.patient_id)
            .where(PatientBooking.appointment_at >= start, PatientBooking.appointment_at < end)
            .order_by(PatientBooking.appointment_at, PatientBooking.id)
        ).all()
        return [{**_row(booking), "patient_name": patient.full_name, "phone": patient.phone_number}
                for booking, patient in rows]


def list_pending_requests() -> list[dict]:
    """Pending appointment callbacks across all callers, for the calendar's request list."""
    with get_session() as db:
        callbacks = list(db.scalars(select(Callback).where(
            Callback.reason == "appointment_request", Callback.status == "pending",
        ).order_by(Callback.created_at.desc(), Callback.id.desc()).limit(200)))
        call_ids = {row.call_id for row in callbacks if row.call_id}
        inquiries = {
            inquiry.call_id: inquiry for inquiry in db.scalars(
                select(InboundInquiry).where(InboundInquiry.call_id.in_(call_ids))
            )
        } if call_ids else {}
        out = []
        for row in callbacks:
            caller = db.get(Caller, row.caller_id) if row.caller_id else None
            patient = (db.get(Patient, caller.patient_id) if caller and caller.patient_id else
                       db.scalar(select(Patient).where(Patient.phone_number == row.phone)))
            out.append({
                "id": row.id,
                "name": (patient.full_name if patient else None) or (caller.name if caller else None) or row.name,
                "phone": patient.phone_number if patient else row.phone,
                "preferred_slot": row.preferred_slot,
                "preferred_slot_en": _preferred_slot_en(inquiries.get(row.call_id)),
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "patient_id": patient.id if patient else None,
            })
        return out


def create_booking_for_person(name: str, phone: str, when: datetime, stage: str | None,
                              actor: str | None) -> dict:
    """Book a confirmed visit by name + phone; creates the patient when the phone is new."""
    when = _date(when)
    name = (name or "").strip()
    if not name:
        raise BookingError("Patient name is required.")
    phone = normalize_phone((phone or "").strip())
    if not phone.startswith("+") or len(phone) < 8:
        raise BookingError("Enter a valid phone number.")
    if stage and not S.is_stage(stage):
        raise BookingError("Invalid patient stage.")
    try:
        with get_session() as db:
            patient = db.scalar(select(Patient).where(Patient.phone_number == phone))
            created = False
            if not patient:
                # A new patient starts in OPD without an episode (stage moves go through move_patient_stage);
                # the booking itself carries the chosen visit stage.
                patient = Patient(
                    full_name=name, phone_number=phone, care_stage="opd",
                    call_opted_out=False, updated_by=actor,
                )
                db.add(patient)
                db.flush()
                created = True
            row = _insert_booking(db, patient, when, stage, actor, None)
            return {**row, "patient_name": patient.full_name, "phone": patient.phone_number,
                    "patient_created": created}
    except IntegrityError as exc:
        raise BookingError("This appointment time is already booked. Choose another time.", 409) from exc


def change_booking(booking_id: int, action: str, when: datetime | None, actor: str | None) -> dict:
    if action not in ("reschedule", "complete", "cancel"):
        raise BookingError("Invalid appointment action.")
    if action == "reschedule":
        when = _date(when)
    try:
        with get_session() as db:
            booking = db.scalar(select(PatientBooking).where(PatientBooking.id == booking_id).with_for_update())
            if not booking:
                raise BookingError("Appointment not found.", 404)
            if booking.status != "confirmed":
                raise BookingError("Only confirmed appointments can be changed.", 409)
            _check_reminders(db, booking)
            previous_at, previous_status = booking.appointment_at, booking.status
            if action == "reschedule":
                booking.appointment_at = when
            else:
                booking.status = "completed" if action == "complete" else "cancelled"
            booking.updated_by = actor
            db.flush()
            _event(db, booking, action, actor, previous_at, previous_status)
            db.flush()
            return _row(booking)
    except IntegrityError as exc:
        raise BookingError("This appointment time is already booked. Choose another time.", 409) from exc


def list_history(booking_id: int) -> list[dict]:
    with get_session() as db:
        if not db.get(PatientBooking, booking_id):
            raise BookingError("Appointment not found.", 404)
        return [{
            "action": event.action, "previous_at": event.previous_at.isoformat() if event.previous_at else None,
            "appointment_at": event.appointment_at.isoformat(), "previous_status": event.previous_status,
            "status": event.status, "actor": event.actor,
            "created_at": event.created_at.isoformat() if event.created_at else None,
        } for event in db.scalars(select(PatientBookingEvent)
                                   .where(PatientBookingEvent.booking_id == booking_id)
                                   .order_by(PatientBookingEvent.id))]
