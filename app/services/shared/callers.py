import logging

from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.database import get_session
from app.models.caller import Caller

logger = logging.getLogger(__name__)


def _usable(phone: str | None) -> bool:
    """'unknown' and blank numbers must never become a person (they would merge strangers)."""
    return bool(phone) and phone != "unknown"


def register_call(phone: str) -> int | None:
    """A call just started from this number. Create the person, or count one more call. Returns callers.id."""
    if not _usable(phone):
        return None
    stmt = pg_insert(Caller).values(phone=phone, status="open", total_calls=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=["phone"],
        set_={
            "total_calls": Caller.total_calls + 1,                      # atomic, safe for two calls at once
            "last_call_at": func.now(),
            "updated_at": func.now(),
            "status": case((Caller.status == "declined", "open"), else_=Caller.status),  # a new call reopens
        },
    ).returning(Caller.id)
    try:
        with get_session() as db:
            return db.execute(stmt).scalar_one()
    except Exception:
        logger.exception("❌ [Callers] Could not register the call for %s", phone)
        return None

def register_outbound_call(
    phone: str, patient_id: int | None = None, name: str | None = None
) -> int | None:
    """Count an answered outbound call without changing an existing person's status.
    When the number belongs to a known patient, the person is linked and approved, so a
    reminder call to an existing patient never appears as a new caller."""
    if not _usable(phone):
        return None

    if patient_id is None:
        try:
            from app.models.patient import Patient
            with get_session() as db:
                patient_id = db.scalar(select(Patient.id).where(Patient.phone_number == phone))
        except Exception:
            logger.exception("❌ [Callers] Could not find the patient for %s", phone)

    values = {
        "phone": phone,
        "status": "approved" if patient_id else "open",
        "total_calls": 1,
    }
    if patient_id:
        values["patient_id"] = patient_id
    if name:
        values["name"] = name

    stmt = pg_insert(Caller).values(**values)
    updates = {
        "total_calls": Caller.total_calls + 1,
        "last_call_at": func.now(),
        "updated_at": func.now(),
    }
    if patient_id:
        updates["patient_id"] = func.coalesce(Caller.patient_id, patient_id)
        updates["status"] = case((Caller.status == "declined", "declined"), else_="approved")
        if name:
            updates["name"] = func.coalesce(Caller.name, name)
    stmt = stmt.on_conflict_do_update(index_elements=["phone"], set_=updates).returning(Caller.id)

    try:
        with get_session() as db:
            return db.execute(stmt).scalar_one()
    except Exception:
        logger.exception("❌ [Callers] Could not register outbound call")
        return None
    
def find_caller_id(phone: str) -> int | None:
    """Look the person up without counting a new call (resumed calls, callbacks)."""
    if not _usable(phone):
        return None
    try:
        with get_session() as db:
            return db.scalar(select(Caller.id).where(Caller.phone == phone))
    except Exception:
        logger.exception("❌ [Callers] Could not look up %s", phone)
        return None


def set_identity(phone: str, name: str | None = None, date_of_birth: str | None = None,
                 age: int | None = None, age_recorded_on: str | None = None,
                 location: str | None = None) -> None:
    """Remember the latest confirmed name / age / date of birth. A blank value never erases what we know."""
    values = {}
    if name and name.strip():
        values["name"] = name.strip()
    if location and location.strip():
        values["location"] = location.strip()[:200]
    if date_of_birth and str(date_of_birth).strip():
        values["date_of_birth"] = str(date_of_birth).strip()
    if age is not None:
        values["age"] = int(age)
        if age_recorded_on:
            try:
                from datetime import date
                values["age_recorded_on"] = date.fromisoformat(str(age_recorded_on))
            except ValueError:
                pass
    if not values or not _usable(phone):
        return
    try:
        with get_session() as db:
            db.execute(update(Caller).where(Caller.phone == phone).values(**values, updated_at=func.now()))
    except Exception:
        logger.exception("❌ [Callers] Could not save the identity for %s", phone)
