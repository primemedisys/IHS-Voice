"""
app/services/outbound/campaigns.py
──────────────────────────────────
Bulk reminder campaigns.

A campaign answers three questions before anything is scheduled:
  * who can be called        (eligible)
  * who cannot, and why      (opted out / no consent / duplicates / not in stage)
  * what will be created     (counts + per-patient rows)

The rules are the same as a single reminder: one phone number, one appointment
time, pre-op needs a surgery plan, post-op needs a completed surgery.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.database import get_session
from app.domain import stages as S
from app.models.appointment import Appointment
from app.models.campaign import Campaign
from app.models.care_episode import CareEpisode
from app.models.patient import Patient
from app.models.surgery_plan import SurgeryPlan
from app.services.outbound.appointments import IST

logger = logging.getLogger("voice.campaigns")

BUCKETS = (
    "eligible",
    "opted_out",
    "no_consent",
    "duplicate",
    "already_scheduled",
    "excluded",
)

# A reminder at these statuses still occupies the phone + appointment time.
_OPEN_STATUSES = ("pending", "calling", "expired")


# ==================================================
# RULES
# ==================================================

def _clean_ids(patient_ids: list[int]) -> list[int]:
    seen: set[int] = set()
    ordered: list[int] = []
    for pid in patient_ids:
        if pid not in seen:
            seen.add(pid)
            ordered.append(pid)
    return ordered


def _stage_links(db, patient: Patient, stage: str) -> tuple[dict | None, str | None]:
    """Ids needed for a pre-op/post-op reminder, or the reason it is not allowed."""
    if stage == S.OPD:
        return {}, None

    episode = db.scalar(select(CareEpisode).where(
        CareEpisode.patient_id == patient.id,
        CareEpisode.status == S.EPISODE_ACTIVE,
        CareEpisode.stage == stage,
    ))
    if not episode:
        label = "pre-op" if stage == S.PRE_OP else "post-op"
        return None, f"patient is not in {label}"

    plan = db.scalar(select(SurgeryPlan).where(SurgeryPlan.care_episode_id == episode.id))
    if stage == S.PRE_OP:
        if not plan or plan.status == S.PLAN_CANCELLED:
            return None, "no surgery plan"
    elif not plan or plan.status != S.PLAN_COMPLETED:
        return None, "surgery is not completed"

    return {"care_episode_id": episode.id, "surgery_plan_id": plan.id}, None


def _classify(db, patient: Patient, stage: str, appointment_at: datetime):
    """Return (bucket, reason, links) for one patient."""
    if not patient.reminder_consent:
        return "no_consent", "no consent for reminder calls", None
    if patient.call_opted_out:
        return "opted_out", "patient opted out of reminder calls", None

    links, problem = _stage_links(db, patient, stage)
    if problem:
        return "excluded", problem, None

    # One active reminder per patient: a pending/calling/expired reminder blocks a new one,
    # even at a different appointment time (otherwise the patient receives two calls).
    open_reminder = db.scalar(
        select(Appointment)
        .where(
            Appointment.phone == patient.phone_number,
            Appointment.status.in_(_OPEN_STATUSES),
        )
        .order_by(Appointment.appointment_at)
    )
    if open_reminder:
        when = open_reminder.appointment_at.astimezone(IST).strftime("%d %b %Y, %I:%M %p")
        return "already_scheduled", f"already has a pending reminder on {when}", None

    existing = db.scalar(select(Appointment).where(
        Appointment.phone == patient.phone_number,
        Appointment.appointment_at == appointment_at,
    ))
    if existing:
        if existing.status in _OPEN_STATUSES:
            return "already_scheduled", "a reminder for this appointment time is already scheduled", None
        return "duplicate", "this phone already has an appointment at this time", None

    return "eligible", None, links


def _preview_in(db, stage: str, patient_ids: list[int], appointment_at: datetime) -> dict:
    buckets: dict[str, list[dict]] = {name: [] for name in BUCKETS}
    patients = {p.id: p for p in db.scalars(select(Patient).where(Patient.id.in_(patient_ids)))}

    for pid in patient_ids:
        patient = patients.get(pid)
        if not patient:
            buckets["excluded"].append({"patient_id": pid, "reason": "patient not found"})
            continue

        bucket, reason, links = _classify(db, patient, stage, appointment_at)
        buckets[bucket].append({
            "patient_id": patient.id,
            "name": patient.full_name,
            "phone": patient.phone_number,
            "reason": reason,
            "links": links,
        })

    return {
        "counts": {name: len(buckets[name]) for name in BUCKETS},
        "buckets": buckets,
    }


def _validate(stage: str, patient_ids: list[int], appointment_at: datetime, scheduled_call_at: datetime) -> None:
    if stage not in S.ALL_STAGES:
        raise ValueError("Stage must be opd, pre_op or post_op.")
    if not patient_ids:
        raise ValueError("Select at least one patient.")
    if appointment_at.utcoffset() is None or scheduled_call_at.utcoffset() is None:
        raise ValueError("Dates must include a timezone, such as +05:30.")
    now = datetime.now(timezone.utc)
    if appointment_at <= now or scheduled_call_at <= now:
        raise ValueError("Appointment and call times must be in the future.")


# ==================================================
# PUBLIC
# ==================================================

def preview(stage: str, patient_ids: list[int], appointment_at: datetime) -> dict:
    """Counts only. Nothing is written to the database. Consent comes from each patient's saved record."""
    stage = stage.strip().lower()
    ids = _clean_ids(patient_ids)
    if stage not in S.ALL_STAGES:
        raise ValueError("Stage must be opd, pre_op or post_op.")
    if not ids:
        raise ValueError("Select at least one patient.")
    if appointment_at.utcoffset() is None:
        raise ValueError("Dates must include a timezone, such as +05:30.")
    if appointment_at <= datetime.now(timezone.utc):
        raise ValueError("Appointment time must be in the future.")

    with get_session() as db:
        return _preview_in(db, stage, ids, appointment_at)


def create(
    name: str,
    stage: str,
    patient_ids: list[int],
    appointment_at: datetime,
    scheduled_call_at: datetime,
    reminder_message: str,
    language: str | None,
    created_by: str | None,
) -> dict:
    """Create one campaign and a pending reminder for every eligible patient."""
    name = (name or "").strip()
    reminder_message = (reminder_message or "").strip()
    stage = stage.strip().lower()
    ids = _clean_ids(patient_ids)

    if not name:
        raise ValueError("Campaign name cannot be empty.")
    if not reminder_message:
        raise ValueError("Reminder message cannot be empty.")
    language = language.strip().lower() if language else None
    if language not in (None, "en", "hi", "or"):
        raise ValueError("Language must be en, hi, or or.")
    _validate(stage, ids, appointment_at, scheduled_call_at)

    with get_session() as db:
        preview = _preview_in(db, stage, ids, appointment_at)
        campaign = Campaign(
            name=name,
            stage=stage,
            reminder_message=reminder_message,
            appointment_at=appointment_at,
            scheduled_call_at=scheduled_call_at,
            language=language,
            status="active",
            created_by=created_by,
            eligible_count=preview["counts"]["eligible"],
            opted_out_count=preview["counts"]["opted_out"],
            no_consent_count=preview["counts"]["no_consent"],
            duplicate_count=preview["counts"]["duplicate"],
            already_scheduled_count=preview["counts"]["already_scheduled"],
            excluded_count=preview["counts"]["excluded"],
        )
        db.add(campaign)
        db.flush()

        created = 0
        skipped = 0
        for row in preview["buckets"]["eligible"]:
            links = row["links"] or {}
            try:
                with db.begin_nested():
                    db.add(Appointment(
                        patient_name=row["name"],
                        phone=row["phone"],
                        patient_id=row["patient_id"],
                        campaign_id=campaign.id,
                        stage=stage,
                        care_episode_id=links.get("care_episode_id"),
                        surgery_plan_id=links.get("surgery_plan_id"),
                        appointment_at=appointment_at,
                        scheduled_call_at=scheduled_call_at,
                        reminder_message=reminder_message,
                        language=language,
                        status="pending",
                        attempts=0,
                        updated_by=created_by,
                    ))
                created += 1
            except IntegrityError:
                # Another reminder appeared between the check and the insert.
                skipped += 1
                logger.warning("campaign %s: skipped duplicate for %s", campaign.id, row["phone"])

        if created == 0:
            campaign.status = "cancelled"
            db.flush()
            raise ValueError("No eligible reminders to schedule.")

        result = _campaign_dict(campaign)
        result["created"] = created
        result["skipped"] = skipped
        result["counts"] = preview["counts"]
        logger.info("campaign %s '%s': %s reminders created, %s skipped",
                    campaign.id, campaign.name, created, skipped)
        return result


def list_campaigns(status: str | None = None, limit: int = 100) -> list[dict]:
    with get_session() as db:
        query = select(Campaign).order_by(Campaign.created_at.desc())
        if status:
            query = query.where(Campaign.status == status)
        rows = list(db.scalars(query.limit(max(1, min(limit, 500)))))
        ids = [c.id for c in rows]
        progress = _progress(db, ids) if ids else {}
        return [{**_campaign_dict(c), "progress": progress.get(c.id, {})} for c in rows]


def get_campaign(campaign_id: int) -> dict | None:
    with get_session() as db:
        campaign = db.get(Campaign, campaign_id)
        if not campaign:
            return None
        progress = _progress(db, [campaign.id]).get(campaign.id, {})
        return {**_campaign_dict(campaign), "progress": progress}


def campaign_patients(campaign_id: int) -> list[dict] | None:
    with get_session() as db:
        if not db.get(Campaign, campaign_id):
            return None
        rows = db.scalars(
            select(Appointment)
            .where(Appointment.campaign_id == campaign_id)
            .order_by(Appointment.id)
        )
        return [
            {
                "id": a.id,
                "patient_id": a.patient_id,
                "name": a.patient_name,
                "phone": a.phone,
                "status": a.status,
                "outcome": a.outcome,
                "attempts": a.attempts,
                "scheduled_call_at": a.scheduled_call_at.astimezone(IST).isoformat()
                if a.scheduled_call_at else None,
            }
            for a in rows
        ]


def cancel(campaign_id: int, updated_by: str | None) -> dict | None:
    """Cancel the campaign and every reminder in it that has not started yet."""
    with get_session() as db:
        campaign = db.scalar(select(Campaign).where(Campaign.id == campaign_id).with_for_update())
        if not campaign:
            return None
        if campaign.status == "cancelled":
            return _campaign_dict(campaign)

        campaign.status = "cancelled"
        db.execute(
            update(Appointment)
            .where(Appointment.campaign_id == campaign_id, Appointment.status == "pending")
            .values(status="cancelled", updated_by=updated_by)
        )
        db.flush()
        return _campaign_dict(campaign)


# ==================================================
# FORMATTING
# ==================================================

def _campaign_dict(c: Campaign) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "stage": c.stage,
        "reminder_message": c.reminder_message,
        "language": c.language,
        "appointment_at": c.appointment_at.astimezone(IST).isoformat(),
        "scheduled_call_at": c.scheduled_call_at.astimezone(IST).isoformat(),
        "status": c.status,
        "created_by": c.created_by,
        "created_at": c.created_at.astimezone(IST).isoformat() if c.created_at else None,
        "counts": {
            "eligible": c.eligible_count,
            "opted_out": c.opted_out_count,
            "no_consent": c.no_consent_count,
            "duplicate": c.duplicate_count,
            "already_scheduled": c.already_scheduled_count,
            "excluded": c.excluded_count,
        },
    }


def _progress(db, campaign_ids: list[int]) -> dict[int, dict]:
    rows = db.execute(
        select(Appointment.campaign_id, Appointment.status, func.count())
        .where(Appointment.campaign_id.in_(campaign_ids))
        .group_by(Appointment.campaign_id, Appointment.status)
    ).all()
    out: dict[int, dict] = {}
    for campaign_id, status, count in rows:
        out.setdefault(campaign_id, {})[status] = count
    return out
