"""Track OPD visits without modifying appointments, reminders or patient records."""
from datetime import datetime, timezone

from sqlalchemy import select

from app.database import get_session
from app.domain import stages as S
from app.models.opd_visit import OpdVisit
from app.models.patient import Patient
from app.services.shared.stages import stage_of


class VisitError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def visit_row(visit: OpdVisit) -> dict:
    return {
        "id": visit.id, "patient_id": visit.patient_id, "status": visit.status,
        "started_at": visit.started_at.isoformat() if visit.started_at else None,
        "completed_at": visit.completed_at.isoformat() if visit.completed_at else None,
        "started_by": visit.started_by, "completed_by": visit.completed_by,
    }


def latest_visit(db, patient_id: int) -> OpdVisit | None:
    return db.scalar(select(OpdVisit).where(OpdVisit.patient_id == patient_id).order_by(OpdVisit.id.desc()).limit(1))


def start_initial_visit(db, patient_id: int, actor: str | None) -> None:
    """Record tracking of a newly approved patient, not appointment attendance."""
    db.add(OpdVisit(patient_id=patient_id, status="active", started_at=datetime.now(timezone.utc),
                    started_by=actor))


def change_visit(patient_id: int, action: str, actor: str | None = None) -> dict:
    if action not in ("start", "complete"):
        raise VisitError("Invalid visit action.")
    with get_session() as db:
        patient = db.scalar(select(Patient).where(Patient.id == patient_id).with_for_update())
        if not patient:
            raise VisitError("Patient not found.", 404)
        if stage_of(db, patient) != S.OPD:
            raise VisitError("OPD visits can only be changed while the patient is in OPD.", 409)
        latest = latest_visit(db, patient_id)
        now = datetime.now(timezone.utc)
        if action == "start":
            if latest and latest.status == "active":
                raise VisitError("An OPD visit is already active.", 409)
            visit = OpdVisit(patient_id=patient_id, status="active", started_at=now, started_by=actor)
            db.add(visit)
        else:
            if latest and latest.status == "completed":
                raise VisitError("The latest OPD visit is already completed.", 409)
            if latest is None:
                # Legacy patient: staff confirmed completion; original start is unknown.
                visit = OpdVisit(patient_id=patient_id, status="completed", completed_at=now, completed_by=actor)
                db.add(visit)
            else:
                visit = latest
                visit.status = "completed"
                visit.completed_at = now
                visit.completed_by = actor
        db.flush()
        return visit_row(visit)
