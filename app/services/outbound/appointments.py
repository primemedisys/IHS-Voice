"""
app/services/outbound/appointments.py
───────────────────────────────────
Everything about reminder appointments: importing the Excel sheet, choosing who to call,
and saving what happened. Like the other services, these are plain blocking functions;
async code calls them with asyncio.to_thread().
"""

import io
import logging
from datetime import date, datetime, time, timedelta, timezone

from openpyxl import load_workbook
from sqlalchemy import and_, func, or_, select

from app.config import settings
from app.database import get_session
from app.domain import stages as S

# from app.models.appointment import Appointment
# from app.services.shared import patients as patient_service

from app.models.appointment import Appointment
from app.models.appointment_attempt import AppointmentAttempt
from app.models.call_logs import CallLog
from app.models.campaign import Campaign
from app.models.care_episode import CareEpisode
from app.models.patient import Patient
from app.models.surgery_plan import SurgeryPlan
from app.services.shared import patients as patient_service
from app.services.shared.notifications import notify_doctor

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving time

# Accepted column headings in the Excel sheet (case-insensitive).
_COLUMNS = {
    "name": {"name", "patient name", "patient", "full name"},
    "phone": {"phone", "mobile", "phone number", "mobile number", "contact"},
    "dob": {"dob", "date of birth", "date_of_birth", "birth date"},
    "date": {"date", "appointment date"},
    "time": {"time", "appointment time"},
    "call_date": {"call date"},
    "call_time": {"call time"},
    "reminder_message": {"reminder message"},
    "age": {"age"},
    "injury": {"injury", "injury details"},
    "language": {"language", "lang"},
    "consent": {"consent", "reminder consent"},
}

# Age or DOB is checked row by row (DOB is optional; when present the age is derived from it).
_REQUIRED = (
    "name", "phone", "date", "time",
    "call_date", "call_time", "reminder_message",
)

_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y", "%d %b %Y", "%d %B %Y")
_TIME_FORMATS = ("%I:%M %p", "%I:%M%p", "%H:%M", "%H:%M:%S", "%I %p")
_LANGUAGES = {"en": "en", "english": "en", "hi": "hi", "hindi": "hi", "or": "or", "odia": "or", "oriya": "or"}
_NO = {"no", "n", "false", "0", "declined"}

# _STATUS_BY_OUTCOME = {"confirmed": "confirmed", "reschedule": "reschedule", "cancel": "cancelled"}

_OUTCOME_ALIASES = {"confirmed": "confirmed", "reschedule": "reschedule",
                    "cancel": "cancelled", "cancelled": "cancelled", "callback": "callback",
                    "needs_help": "needs_help"}          # pre-op: instructions not received, or a question for the clinic

_PLIVO_FAIL_OUTCOME = {"busy": "busy", "failed": "failed", "no-answer": "no_answer",
                       "timeout": "no_answer", "cancel": "no_answer"}

def _now() -> datetime:
    return datetime.now(timezone.utc)

# ==================================================
# EXCEL IMPORT
# ==================================================

def _parse_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_time(value) -> time | None:
    if isinstance(value, datetime):
        return value.time()
    if isinstance(value, time):
        return value
    text = str(value or "").strip().upper()
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def _clean_phone(value) -> str | None:
    """'98765 43210', 9876543210 (a number cell) or '+91...' -> '+919876543210'. None if it is not usable."""
    if value is None:
        return None
    if isinstance(value, float):
        value = int(value)
    raw = str(value).strip()
    if not raw:
        return None
    phone = patient_service.normalize_phone(raw)
    return phone if phone.startswith("+") and phone[1:].isdigit() and len(phone) >= 11 else None

def import_excel(content: bytes) -> dict:
    """Import appointment reminders from an .xlsx file."""
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as e:
        raise ValueError("Could not read the file. Upload an .xlsx Excel file.") from e

    try:
        rows = workbook.active.iter_rows(values_only=True)
        header = next(rows, None)
        if not header:
            raise ValueError("The sheet is empty.")

        columns: dict[str, int] = {}
        for index, heading in enumerate(header):
            key = str(heading or "").strip().lower()
            for field, names in _COLUMNS.items():
                if key in names:
                    columns[field] = index

        missing = [field for field in _REQUIRED if field not in columns]
        if missing:
            raise ValueError(
                "Missing column(s): " + ", ".join(missing)
            )

        def cell(row, field):
            index = columns.get(field)
            return row[index] if index is not None and index < len(row) else None

        imported = 0
        linked = 0
        created = 0
        skipped: list[dict] = []
        now = _now()

        with get_session() as db:
            for number, row in enumerate(rows, start=2):
                if not any(value not in (None, "") for value in row):
                    continue

                name = str(cell(row, "name") or "").strip()
                phone = _clean_phone(cell(row, "phone"))
                dob = _parse_date(cell(row, "dob"))
                appointment_day = _parse_date(cell(row, "date"))
                appointment_time = _parse_time(cell(row, "time"))
                call_day = _parse_date(cell(row, "call_date"))
                call_time = _parse_time(cell(row, "call_time"))
                message = str(cell(row, "reminder_message") or "").strip()
                injury = str(cell(row, "injury") or "").strip() or None
                age_value = cell(row, "age")
                age = None
                age_invalid = False
                reason = None

                if age_value not in (None, ""):
                    try:
                        age_number = float(age_value)
                        if not age_number.is_integer() or not 0 <= age_number <= 120:
                            raise ValueError
                        age = int(age_number)
                    except (TypeError, ValueError, OverflowError):
                        age_invalid = True

                # DOB is optional; when supplied it is authoritative and the age is derived from it.
                if dob is not None:
                    age = patient_service.age_from_dob(dob)

                if not reason:
                    if not name:
                        reason = "missing name"
                    elif not phone:
                        reason = "invalid phone number"
                    elif dob is None and age is None:
                        reason = "invalid age" if age_invalid else "missing age or date of birth"
                    elif not appointment_day or not appointment_time:
                        reason = "invalid appointment date or time"
                    elif not call_day or not call_time:
                        reason = "invalid call date or time"
                    elif not message:
                        reason = "missing reminder message"
                    elif str(cell(row, "consent") or "").strip().lower() in _NO:
                        reason = "no consent for reminder calls"

                if reason:
                    skipped.append({"row": number, "reason": reason})
                    continue

                appointment_at = datetime.combine(
                    appointment_day, appointment_time, tzinfo=IST
                )
                scheduled_call_at = datetime.combine(
                    call_day, call_time, tzinfo=IST
                )

                if appointment_at <= now:
                    skipped.append({"row": number, "reason": "appointment is in the past"})
                    continue

                if scheduled_call_at <= now:
                    skipped.append({"row": number, "reason": "call time is in the past"})
                    continue

                exists = db.scalar(
                    select(Appointment.id).where(
                        Appointment.phone == phone,
                        Appointment.appointment_at == appointment_at,
                    )
                )
                if exists:
                    skipped.append({
                        "row": number,
                        "reason": "This phone number already has a reminder at this appointment time.",
                    })
                    continue

                open_row = db.scalar(
                    select(Appointment.id)
                    .where(
                        Appointment.phone == phone,
                        Appointment.status.in_(("pending", "calling", "expired")),
                    )
                    .order_by(Appointment.appointment_at)
                )
                if open_row:
                    skipped.append({
                        "row": number,
                        "reason": "This phone number already has a pending reminder.",
                    })
                    continue

                language = _LANGUAGES.get(
                    str(cell(row, "language") or "").strip().lower()
                )

                patient, patient_created = patient_service.ensure_patient(
                    db, phone=phone, name=name, date_of_birth=dob, age=age,
                    language=language, stage=S.OPD, user="excel_import",
                )
                if patient.call_opted_out or not patient.reminder_consent:
                    skipped.append({"row": number, "reason": "patient has not consented to reminder calls"})
                    continue
                patient_id = patient.id
                created += 1 if patient_created else 0
                linked += 1

                db.add(Appointment(
                    patient_id=patient_id,
                    patient_name=name,
                    phone=phone,
                    appointment_at=appointment_at,
                    scheduled_call_at=scheduled_call_at,
                    patient_age=age,
                    injury_details=injury,
                    reminder_message=message,
                    language=language,
                ))
                imported += 1

        logger.info("✅ [Appointments] Imported %s rows (%s linked to a patient, %s new patients), skipped %s",
                    imported, linked, created, len(skipped))
        return {"imported": imported, "linked": linked, "needs_linking": 0,
                "created_patients": created, "skipped": skipped}
    finally:
        workbook.close()


# ==================================================
# CHOOSING WHO TO CALL
# ==================================================

def _open_attempt(db, appointment: Appointment, now: datetime) -> None:
    last_no = db.scalar(
        select(func.max(AppointmentAttempt.attempt_no))
        .where(AppointmentAttempt.appointment_id == appointment.id)
    ) or 0
    db.add(AppointmentAttempt(
        appointment_id=appointment.id, attempt_no=last_no + 1, placed_at=now))


def _latest_attempt(db, appointment_id: int) -> AppointmentAttempt | None:
    return db.scalar(
        select(AppointmentAttempt)
        .where(AppointmentAttempt.appointment_id == appointment_id)
        .order_by(AppointmentAttempt.attempt_no.desc())
        .limit(1)
    )


def _retry_or_give_up(appointment: Appointment, now: datetime) -> bool:
    """Try again later, or stop. Returns True when all attempts are used up."""
    if appointment.attempts >= settings.OUTBOUND_MAX_ATTEMPTS:
        appointment.status = "no_answer"
        return True
    appointment.status = "pending"
    appointment.next_attempt_at = now + timedelta(minutes=settings.OUTBOUND_RETRY_MINUTES)
    return False


def _notify_gave_up(appointment_id: int, name: str) -> None:
    notify_doctor(
        f"Reminder call failed after {settings.OUTBOUND_MAX_ATTEMPTS} attempts "
        f"(appointment #{appointment_id}, {name}). Please contact the patient.",
        level="warning",
    )


def housekeeping() -> None:
    """Unstick calls that never reported back."""
    now = _now()
    gave_up: list[tuple[int, str]] = []
    with get_session() as db:
        stale = now - timedelta(minutes=20)
        for appointment in db.scalars(select(Appointment).where(
                Appointment.status == "calling", Appointment.last_attempt_at < stale)):
            logger.warning("⚠️ [Appointments] Call for %s never reported back", appointment.id)
            attempt = _latest_attempt(db, appointment.id)
            if attempt and not attempt.outcome:
                attempt.outcome = "failed"
            if _retry_or_give_up(appointment, now):
                gave_up.append((appointment.id, appointment.patient_name))
    for appointment_id, name in gave_up:
        _notify_gave_up(appointment_id, name)


def _stage_is_callable_now():
    """SQL condition: the reminder's stage is one we call about, and a pre-op or post-op reminder is only
    called while the patient still has an ACTIVE episode in that same stage (not after surgery was
    cancelled, the episode was completed, or the patient moved on)."""
    active_episode = (
        select(CareEpisode.id)
        .where(
            CareEpisode.id == Appointment.care_episode_id,
            CareEpisode.patient_id == Appointment.patient_id,
            CareEpisode.status == S.EPISODE_ACTIVE,
            CareEpisode.stage == Appointment.stage,
        )
        .exists()
    )
    return and_(
        Appointment.stage.in_(S.OUTBOUND_STAGES),
        or_(Appointment.stage == S.OPD, active_episode),
    )


def claim_due(limit: int) -> list[dict]:
    """Claim reminders whose call time has arrived.
    Only appointments linked to a patient who has NOT opted out."""
    now = _now()
    with get_session() as db:
        in_progress = db.scalar(
            select(func.count()).select_from(Appointment).where(Appointment.status == "calling")
        ) or 0
        slots = min(limit, settings.OUTBOUND_MAX_CONCURRENT - in_progress)
        if slots <= 0:
            return []

        rows = db.scalars(
            select(Appointment)
            .join(Patient, Patient.id == Appointment.patient_id)
            .outerjoin(Campaign, Campaign.id == Appointment.campaign_id)
            .where(
                Patient.call_opted_out.is_(False),
                Patient.reminder_consent.is_(True),
                _stage_is_callable_now(),
                Appointment.status == "pending",
                Appointment.appointment_at > now,
                Appointment.attempts < settings.OUTBOUND_MAX_ATTEMPTS,
                Appointment.scheduled_call_at.is_not(None),
                Appointment.scheduled_call_at <= now,
                or_(Appointment.next_attempt_at.is_(None), Appointment.next_attempt_at <= now),
                # A cancelled campaign must never be dialled.
                or_(Appointment.campaign_id.is_(None), Campaign.status == "active"),
            )
            .order_by(Appointment.scheduled_call_at)
            .limit(slots)
            .with_for_update(skip_locked=True, of=Appointment)
        ).all()

        claimed = []
        for appointment in rows:
            appointment.status = "calling"
            appointment.attempts += 1
            appointment.last_attempt_at = now
            _open_attempt(db, appointment, now)
            claimed.append({"id": appointment.id, "name": appointment.patient_name,
                            "phone": appointment.phone})
        return claimed


def claim_one(appointment_id: int) -> dict | None:
    """Claim a manual call only when a linked patient has saved reminder consent."""
    now = _now()
    with get_session() as db:
        appointment = db.scalar(
            select(Appointment).where(Appointment.id == appointment_id).with_for_update())
        if not appointment or appointment.status == "calling":
            return None
        patient = db.get(Patient, appointment.patient_id) if appointment.patient_id else None
        if not patient or patient.call_opted_out or not patient.reminder_consent:
            return None
        if appointment.stage not in S.OUTBOUND_STAGES:
            return None
        if appointment.stage in S.EPISODE_STAGES:
            active = db.scalar(select(CareEpisode.id).where(
                CareEpisode.id == appointment.care_episode_id,
                CareEpisode.patient_id == appointment.patient_id,
                CareEpisode.status == S.EPISODE_ACTIVE, CareEpisode.stage == appointment.stage))
            if not active:
                return None
        appointment.status = "calling"
        appointment.attempts += 1
        appointment.last_attempt_at = now
        db.flush()
        _open_attempt(db, appointment, now)
        return {"id": appointment.id, "name": appointment.patient_name, "phone": appointment.phone}

# ==================================================
# WHAT HAPPENED ON THE CALL
# ==================================================

def save_reminder_result(appointment_id: int, condition: str) -> bool:
    """Save the patient's note. Does NOT complete the reminder; only record_outcome does."""
    try:
        with get_session() as db:
            appointment = db.scalar(
                select(Appointment).where(Appointment.id == appointment_id).with_for_update())
            if not appointment or appointment.status != "calling":
                return False
            appointment.feeling_note = condition.strip()
        return True
    except Exception:
        logger.exception("Could not save reminder result for appointment %s", appointment_id)
        return False

def get_brief(appointment_id: int | None) -> dict | None:
    if not appointment_id:
        return None
    with get_session() as db:
        appointment = db.get(Appointment, appointment_id)
        if not appointment:
            return None
        
        patient = db.get(Patient, appointment.patient_id) if appointment.patient_id else None
        language = appointment.language or (patient.preferred_language if patient else None)
        expected_age = patient_service.effective_age(patient) if patient else None
        if expected_age is None:
            expected_age = appointment.patient_age

        surgery = None
        if appointment.surgery_plan_id:
            plan = db.get(SurgeryPlan, appointment.surgery_plan_id)
            if plan:
                surgery = {"procedure_name": plan.procedure_name, "planned_date": plan.planned_date,
                           "actual_date": plan.actual_date, "status": plan.status}
        return {
            "id": appointment.id,
            "stage": appointment.stage,
            "surgery": surgery,
            "patient_id": appointment.patient_id,
            "name": appointment.patient_name,
            "phone": appointment.phone,
            "appointment_at": appointment.appointment_at,
            "scheduled_call_at": appointment.scheduled_call_at,
            "patient_age": appointment.patient_age,
            "expected_age": expected_age,
            "injury_details": appointment.injury_details,
            "reminder_message": appointment.reminder_message,
            "language": language,
        }

def set_call_uuid(appointment_id: int, call_uuid: str, *, authoritative: bool = False) -> None:
    if not call_uuid:
        return
    with get_session() as db:
        appointment = db.get(Appointment, appointment_id)
        if appointment:
            attempt = _latest_attempt(db, appointment_id)
            # The create-call response carries a request UUID. Never let it overwrite
            # the real CallUUID already received by an early answer webhook.
            if not authoritative and attempt and attempt.provider_call_id:
                return
            appointment.call_uuid = call_uuid
            if attempt:
                attempt.provider_call_id = call_uuid[:64]


def mark_voicemail(appointment_id: int, call_uuid: str) -> bool:
    """Record a detected voicemail for this exact live attempt, without a patient decision."""
    if not call_uuid:
        return False
    gave_up_name = None
    with get_session() as db:
        appointment = db.scalar(
            select(Appointment).where(Appointment.id == appointment_id).with_for_update())
        attempt = _latest_attempt(db, appointment_id) if appointment else None
        if not appointment or not attempt or attempt.provider_call_id != call_uuid:
            return False
        if attempt.outcome == "voicemail":
            return True
        if appointment.status != "calling":
            return False
        attempt.answered = False
        attempt.outcome = "voicemail"
        if _retry_or_give_up(appointment, _now()):
            gave_up_name = appointment.patient_name
    if gave_up_name:
        _notify_gave_up(appointment_id, gave_up_name)
    return True


def finish_attempt(appointment_id: int, answered: bool, call_status: str | None = None,
                   hangup_cause: str | None = None, duration: int | None = None,
                   call_uuid: str | None = None) -> None:
    """Plivo says the call ended. A decision already saved by the agent is never overwritten."""
    gave_up_name = None
    with get_session() as db:
        appointment = db.get(Appointment, appointment_id)
        if not appointment:
            return

        # A provider may report a voicemail as an answered call. Preserve our detection,
        # including when a later attempt has already started.
        voicemail_attempt = None
        if call_uuid:
            voicemail_attempt = db.scalar(select(AppointmentAttempt).where(
                AppointmentAttempt.appointment_id == appointment_id,
                AppointmentAttempt.provider_call_id == call_uuid,
                AppointmentAttempt.outcome == "voicemail",
            ))
        if voicemail_attempt:
            voicemail_attempt.hangup_cause = (hangup_cause or "")[:50] or None
            voicemail_attempt.duration_seconds = duration
            return

        attempt = _latest_attempt(db, appointment_id)
        if not call_uuid and attempt and attempt.outcome == "voicemail":
            attempt.hangup_cause = (hangup_cause or "")[:50] or None
            attempt.duration_seconds = duration
            return
        if attempt:
            attempt.answered = answered
            attempt.hangup_cause = (hangup_cause or "")[:50] or None
            attempt.duration_seconds = duration
            if appointment.status == "completed":
                attempt.outcome = "completed"
            elif answered:
                attempt.outcome = "answered"
            else:
                attempt.outcome = _PLIVO_FAIL_OUTCOME.get((call_status or "").lower(), "no_answer")

        if appointment.status != "calling":
            return
        if answered:
            appointment.status = "unconfirmed"      # talked, but no decision saved: NOT completed
        elif _retry_or_give_up(appointment, _now()):
            gave_up_name = appointment.patient_name
    if gave_up_name:
        _notify_gave_up(appointment_id, gave_up_name)


def record_outcome(appointment_id: int | None, outcome: str, feeling: str = "", note: str = "") -> bool:
    """Save what the patient decided. Only here does a reminder become 'completed'."""
    if not appointment_id:
        return False
    try:
        with get_session() as db:
            appointment = db.get(Appointment, appointment_id)
            if not appointment:
                return False
            if outcome == "wrong_person":
                appointment.outcome = "wrong_person"
                appointment.status = "pending"
                appointment.next_attempt_at = _now() + timedelta(minutes=settings.OUTBOUND_RETRY_MINUTES)
            else:
                decided = _OUTCOME_ALIASES.get(outcome)
                if not decided:
                    return False
                appointment.outcome = decided
                appointment.status = "completed"
            details = " | ".join(part for part in (
                f"Feeling: {feeling.strip()}" if feeling.strip() else "",
                f"Note: {note.strip()}" if note.strip() else "") if part)
            if details:
                appointment.feeling_note = details
        return True
    except Exception:
        logger.exception("❌ [Appointments] Could not save the outcome for %s", appointment_id)
        return False

def set_summary(appointment_id: int, summary: str) -> None:
    with get_session() as db:
        appointment = db.get(Appointment, appointment_id)
        if appointment:
            appointment.summary = summary


def set_recording(appointment_id: int, url: str) -> None:
    with get_session() as db:
        appointment = db.get(Appointment, appointment_id)
        if appointment:
            appointment.recording_url = url


def list_appointments(status: str | None = None, limit: int = 100) -> list[dict]:
    """Return appointments and reminder details for the dashboard."""
    with get_session() as db:
        query = (
            select(Appointment)
            .order_by(Appointment.appointment_at.desc())
            .limit(limit)
        )

        if status:
            query = query.where(Appointment.status == status)

        rows = list(db.scalars(query))
        ids = [a.id for a in rows]
        history_ids = set(db.scalars(
            select(AppointmentAttempt.appointment_id).where(AppointmentAttempt.appointment_id.in_(ids))
        ))
        history_ids.update(db.scalars(
            select(CallLog.appointment_id).where(CallLog.appointment_id.in_(ids))
        ))
        return [
            {
                "id": a.id,
                "name": a.patient_name,
                "phone": a.phone,
                "appointment_at": a.appointment_at.astimezone(IST).isoformat(),
                "scheduled_call_at": (
                    a.scheduled_call_at.astimezone(IST).isoformat()
                    if a.scheduled_call_at else None
                ),
                "age": a.patient_age,
                "injury_details": a.injury_details,
                "reminder_message": a.reminder_message,
                "language": a.language,
                "status": a.status,
                "outcome": a.outcome,
                "stage": a.stage,
                "patient_id": a.patient_id,
                "attempts": a.attempts,
                "has_history": a.attempts > 0 or a.id in history_ids,
                "feeling_note": a.feeling_note,
                "summary": a.summary,
                "has_recording": bool(a.recording_url),
            }
            for a in rows
        ]

def list_attempts(appointment_id: int) -> list[dict]:
    with get_session() as db:
        rows = db.scalars(select(AppointmentAttempt)
                          .where(AppointmentAttempt.appointment_id == appointment_id)
                          .order_by(AppointmentAttempt.attempt_no))
        return [{
            "attempt_no": r.attempt_no, "provider_call_id": r.provider_call_id,
            "placed_at": r.placed_at.astimezone(IST).isoformat(),
            "answered": r.answered, "outcome": r.outcome,
            "hangup_cause": r.hangup_cause, "duration_seconds": r.duration_seconds,
        } for r in rows]
