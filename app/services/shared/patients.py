"""
app/services/shared/patients.py
───────────────────────────────
Patient helpers: phone normalizing, lookup by phone, and identity verification.
"""

import logging
from datetime import date
from difflib import SequenceMatcher

import phonenumbers
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.patient import Patient

logger = logging.getLogger(__name__)


def normalize_phone(raw: str, region: str = "IN") -> str:
    """Convert '098765 43210' to '+919876543210'. Returns the input unchanged if it is not valid."""
    try:
        parsed = phonenumbers.parse(raw, region)
        if phonenumbers.is_valid_number(parsed):
            return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except phonenumbers.NumberParseException:
        logger.warning("⚠️ [PatientService] Could not parse phone number")
    return raw


def find_by_phone(db: Session, phone: str) -> Patient | None:
    """Return the patient with this phone number, or None for a new caller."""
    return db.scalar(select(Patient).where(Patient.phone_number == phone))


def age_from_dob(dob: date, today: date | None = None) -> int:
    """Whole years old on `today` (birthday counts as completed)."""
    today = today or date.today()
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def effective_age(patient, today: date | None = None) -> int | None:
    """Age to compare against: exact from DOB when known, else the recorded age adjusted by year."""
    today = today or date.today()
    dob = getattr(patient, "date_of_birth", None)
    if dob is not None:
        if isinstance(dob, str):
            try:
                dob = date.fromisoformat(dob)
            except ValueError:
                dob = None
    if dob is not None:
        return age_from_dob(dob, today)
    age = getattr(patient, "age", None)
    if age is None:
        return None
    recorded = getattr(patient, "age_recorded_on", None)
    if recorded is not None:
        return max(0, int(age) + (today.year - recorded.year))
    return int(age)


def capture_age(patient, age: int, on: date | None = None) -> None:
    """Store a caller/staff stated age without touching DOB."""
    patient.age = int(age)
    patient.age_recorded_on = on or date.today()


def sync_age_from_dob(patient, on: date | None = None) -> int:
    """DOB is authoritative: recalculate and store the age from it."""
    age = age_from_dob(patient.date_of_birth, on)
    patient.age = age
    patient.age_recorded_on = on or date.today()
    return age


def ensure_patient(db: Session, *, phone: str, name: str, date_of_birth: date | None = None,
                   age: int | None = None, age_recorded_on: date | None = None,
                   language: str | None = None, stage: str = "opd",
                   user: str | None = None) -> tuple[Patient, bool]:
    """Return (patient, created). Creates the patient for a new phone so reminders are callable.
    An existing patient keeps their identity; a missing DOB or age is filled when supplied."""
    patient = db.scalar(select(Patient).where(Patient.phone_number == phone))
    if patient:
        if date_of_birth:
            if patient.date_of_birth is None:
                patient.date_of_birth = date_of_birth
            sync_age_from_dob(patient, age_recorded_on)
        elif age is not None and patient.date_of_birth is None and patient.age is None:
            capture_age(patient, age, age_recorded_on)
        if language and not patient.preferred_language:
            patient.preferred_language = language
        return patient, False

    patient = Patient(
        full_name=(name.strip() or "Unknown"),
        phone_number=phone,
        date_of_birth=date_of_birth,
        preferred_language=language,
        care_stage=stage,
        call_opted_out=False,
        updated_by=user,
    )
    if date_of_birth:
        sync_age_from_dob(patient, age_recorded_on)
    elif age is not None:
        capture_age(patient, age, age_recorded_on)
    db.add(patient)
    db.flush()
    return patient, True


def _norm(name: str) -> str:
    """Lowercase a name and collapse extra spaces so comparisons are fair."""
    return " ".join(name.lower().split())


def name_matches(registered: str, given: str) -> bool:
    """Fuzzy name comparison, because speech-to-text misspells names."""
    score = SequenceMatcher(None, _norm(registered or ""), _norm(given or "")).ratio()
    return score >= 0.8


def verify(patient: Patient, given_name: str, given_age: int | str) -> bool:
    """Check name (fuzzy, because speech-to-text misspells) AND age within one year.
    DOB is never asked; an existing patient with only a DOB gets their age calculated from it."""
    try:
        age = int(given_age)
    except (TypeError, ValueError):
        logger.warning("⚠️ [PatientService] Caller gave an invalid age")
        return False
    expected = effective_age(patient)
    if expected is None or not (0 <= age <= 120):
        return False
    return abs(expected - age) <= 1 and name_matches(patient.full_name, given_name)