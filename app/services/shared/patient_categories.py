"""Manage optional, staff-assigned patient labels."""
from sqlalchemy import and_, delete, func, select
from sqlalchemy.exc import IntegrityError

from app.database import get_session
from app.domain import stages as S
from app.models.care_episode import CareEpisode
from app.models.patient import Patient
from app.models.patient_category import PatientCategory, PatientCategoryLink


class CategoryError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def list_categories() -> list[dict]:
    with get_session() as db:
        rows = db.execute(
            select(PatientCategory, func.count(PatientCategoryLink.patient_id))
            .outerjoin(PatientCategoryLink, PatientCategoryLink.category_id == PatientCategory.id)
            .group_by(PatientCategory.id)
            .order_by(func.lower(PatientCategory.name), PatientCategory.id)
        ).all()
        return [{"id": row.id, "name": row.name, "patient_count": count} for row, count in rows]


def create_category(name: str) -> dict:
    name = " ".join(name.split())
    if not name or len(name) > 100:
        raise CategoryError("Enter a category name of up to 100 characters.")
    try:
        with get_session() as db:
            row = PatientCategory(name=name)
            db.add(row)
            db.flush()
            return {"id": row.id, "name": row.name, "patient_count": 0}
    except IntegrityError as exc:
        raise CategoryError("A category with this name already exists.", 409) from exc


def delete_category(category_id: int) -> bool:
    with get_session() as db:
        row = db.scalar(select(PatientCategory).where(PatientCategory.id == category_id).with_for_update())
        if not row:
            return False
        db.execute(delete(PatientCategoryLink).where(PatientCategoryLink.category_id == category_id))
        db.delete(row)
        return True


def list_patient_categories(patient_id: int) -> list[dict]:
    with get_session() as db:
        if db.get(Patient, patient_id) is None:
            raise CategoryError("Patient not found.", 404)
        rows = db.scalars(
            select(PatientCategory)
            .join(PatientCategoryLink, PatientCategoryLink.category_id == PatientCategory.id)
            .where(PatientCategoryLink.patient_id == patient_id)
            .order_by(func.lower(PatientCategory.name), PatientCategory.id)
        )
        return [{"id": row.id, "name": row.name} for row in rows]


def list_category_patients(category_id: int) -> list[dict]:
    with get_session() as db:
        if db.get(PatientCategory, category_id) is None:
            raise CategoryError("Category not found.", 404)
        rows = db.execute(
            select(Patient, CareEpisode.stage)
            .join(PatientCategoryLink, PatientCategoryLink.patient_id == Patient.id)
            .outerjoin(CareEpisode, and_(
                CareEpisode.patient_id == Patient.id, CareEpisode.status == S.EPISODE_ACTIVE
            ))
            .where(PatientCategoryLink.category_id == category_id)
            .order_by(func.lower(Patient.full_name), Patient.id)
        ).all()
        return [{
            "id": patient.id, "full_name": patient.full_name, "phone_number": patient.phone_number,
            "stage": stage if S.is_stage(stage) else (
                patient.care_stage if S.is_stage(patient.care_stage) else S.OPD
            ),
        } for patient, stage in rows]


def add_patients(category_id: int, patient_ids: list[int]) -> dict:
    ids = set(patient_ids)
    if not ids or any(value <= 0 for value in ids):
        raise CategoryError("Select at least one patient.")
    if len(ids) > 500:
        raise CategoryError("Select at most 500 patients at a time.")
    with get_session() as db:
        category = db.scalar(select(PatientCategory).where(
            PatientCategory.id == category_id
        ).with_for_update())
        if not category:
            raise CategoryError("Category not found.", 404)
        found = set(db.scalars(select(Patient.id).where(Patient.id.in_(ids))))
        if found != ids:
            raise CategoryError("One or more patients no longer exist.", 404)
        existing = set(db.scalars(select(PatientCategoryLink.patient_id).where(
            PatientCategoryLink.category_id == category_id, PatientCategoryLink.patient_id.in_(ids)
        )))
        for patient_id in ids - existing:
            db.add(PatientCategoryLink(category_id=category_id, patient_id=patient_id))
        return {"added": len(ids - existing), "already_present": len(existing)}


def remove_patient(category_id: int, patient_id: int) -> bool:
    with get_session() as db:
        result = db.execute(delete(PatientCategoryLink).where(
            PatientCategoryLink.category_id == category_id,
            PatientCategoryLink.patient_id == patient_id,
        ))
        return bool(result.rowcount)
