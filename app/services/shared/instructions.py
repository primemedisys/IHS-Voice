"""
app/services/shared/instructions.py
───────────────────────────────────
Doctor-approved, versioned instructions and Q&A for ONE patient.
The AI may only use rows with status='approved'. Editing an approved row creates a new
draft version; the old approved row stays active until the new one is approved
(then it is archived, never deleted).
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import select

from app.database import get_session
from app.domain import stages as S
from app.models.instruction_question import InstructionQuestion
from app.models.patient_instruction import PatientInstruction

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _check_stage(stage: str) -> str:
    if not S.is_stage(stage):
        raise ValueError(f"Unknown stage '{stage}'. Use one of: {', '.join(S.ALL_STAGES)}.")
    return stage


def _instruction_dict(r: PatientInstruction) -> dict:
    return {
        "id": r.id, 
        "patient_id": r.patient_id, 
        "stage": r.stage,
        "instruction_text": r.instruction_text, 
        "language": r.language,
        "status": r.status, 
        "version": r.version, 
        "supersedes_id": r.supersedes_id,
        "created_by": r.created_by, 
        "approved_by": r.approved_by,
        "approved_at": r.approved_at.isoformat() if r.approved_at else None,
    }


def _question_dict(r: InstructionQuestion) -> dict:
    return {
        "id": r.id, 
        "patient_id": r.patient_id, 
        "stage": r.stage,
        "instruction_id": r.instruction_id,
        "question": r.question, 
        "answer": r.answer, 
        "language": r.language,
        "status": r.status, 
        "version": r.version, 
        "supersedes_id": r.supersedes_id,
        "created_by": r.created_by, 
        "approved_by": r.approved_by,
        "approved_at": r.approved_at.isoformat() if r.approved_at else None,
    }


# ==================================================
# GENERIC VERSIONING (works for both tables)
# ==================================================


def _edit(db, model, row_id: int, fields: dict, user: str | None):
    """Draft -> edit in place. Approved -> new draft version that supersedes it. Archived -> not editable."""
    row = db.get(model, row_id)
    if not row or row.status == "archived":
        return None
    if row.status == "draft":
        for key, value in fields.items():
            setattr(row, key, value)
        return row

    # approved: leave the old one active, create a new draft version
    existing_draft = db.scalar(
        select(model).where(model.supersedes_id == row.id, model.status == "draft")
    )
    target = existing_draft
    if target is None:
        carry = {
            c: getattr(row, c)
            for c in ("patient_id", "language")
        }
        if model is PatientInstruction:
            carry.update(stage=row.stage, instruction_text=row.instruction_text)
        else:
            carry.update(stage=row.stage, instruction_id=row.instruction_id, question=row.question, answer=row.answer)
        target = model(**carry, status="draft", version=row.version + 1,
                       supersedes_id=row.id, created_by=user)
        db.add(target)
    for key, value in fields.items():
        setattr(target, key, value)
    db.flush()
    return target


def _approve(db, model, row_id: int, user: str):
    row = db.get(model, row_id)
    if not row or row.status != "draft":
        return None
    row.status = "approved"
    row.approved_by = user
    row.approved_at = _now()
    if row.supersedes_id:
        old = db.get(model, row.supersedes_id)
        if old and old.status == "approved":
            old.status = "archived"
    return row


def _archive(db, model, row_id: int):
    row = db.get(model, row_id)
    if not row:
        return None
    row.status = "archived"
    return row


# ==================================================
# INSTRUCTIONS
# ==================================================


def create_instruction(patient_id: int, text: str, language: str | None = None,
                       stage: str = "opd", created_by: str | None = None) -> dict:
    _check_stage(stage)
    with get_session() as db:
        row = PatientInstruction(patient_id=patient_id, instruction_text=text.strip(),
                                 language=language, stage=stage, status="draft",
                                 created_by=created_by)
        db.add(row)
        db.flush()
        return _instruction_dict(row)


def update_instruction(instruction_id: int, text: str, language: str | None = None,
                       user: str | None = None) -> dict | None:
    with get_session() as db:
        row = _edit(db, PatientInstruction, instruction_id,
                    {"instruction_text": text.strip(), "language": language}, user)
        return _instruction_dict(row) if row else None


def approve_instruction(instruction_id: int, user: str) -> dict | None:
    with get_session() as db:
        row = _approve(db, PatientInstruction, instruction_id, user)
        return _instruction_dict(row) if row else None


def archive_instruction(instruction_id: int) -> bool:
    with get_session() as db:
        return _archive(db, PatientInstruction, instruction_id) is not None


def list_instructions(patient_id: int, stage: str | None = None) -> list[dict]:
    """All versions (staff view). With `stage`, only that stage's instructions."""
    query = select(PatientInstruction).where(PatientInstruction.patient_id == patient_id)
    if stage:
        query = query.where(PatientInstruction.stage == _check_stage(stage))
    with get_session() as db:
        return [_instruction_dict(r) for r in db.scalars(query.order_by(PatientInstruction.id.desc()))]


def get_approved_instructions(patient_id: int, stage: str = "opd") -> list[dict]:
    """The ONLY function the AI should use. Approved rows of this patient, nothing else."""
    with get_session() as db:
        rows = db.scalars(select(PatientInstruction).where(
            PatientInstruction.patient_id == patient_id,
            PatientInstruction.stage == stage,
            PatientInstruction.status == "approved",
        ).order_by(PatientInstruction.id))
        return [{"text": r.instruction_text, "language": r.language} for r in rows]


# ==================================================
# Q&A
# ==================================================


def create_question(patient_id: int, question: str, answer: str, language: str | None = None,
                    instruction_id: int | None = None, created_by: str | None = None,
                    stage: str = "opd") -> dict:
    _check_stage(stage)
    with get_session() as db:
        row = InstructionQuestion(patient_id=patient_id, question=question.strip(),
                                  answer=answer.strip(), language=language, stage=stage,
                                  instruction_id=instruction_id, status="draft",
                                  created_by=created_by)
        db.add(row)
        db.flush()
        return _question_dict(row)


def update_question(question_id: int, question: str, answer: str, language: str | None = None,
                    user: str | None = None) -> dict | None:
    with get_session() as db:
        row = _edit(db, InstructionQuestion, question_id,
                    {"question": question.strip(), "answer": answer.strip(), "language": language}, user)
        return _question_dict(row) if row else None


def approve_question(question_id: int, user: str) -> dict | None:
    with get_session() as db:
        row = _approve(db, InstructionQuestion, question_id, user)
        return _question_dict(row) if row else None


def archive_question(question_id: int) -> bool:
    with get_session() as db:
        return _archive(db, InstructionQuestion, question_id) is not None


def list_questions(patient_id: int, stage: str | None = None) -> list[dict]:
    query = select(InstructionQuestion).where(InstructionQuestion.patient_id == patient_id)
    if stage:
        query = query.where(InstructionQuestion.stage == _check_stage(stage))
    with get_session() as db:
        return [_question_dict(r) for r in db.scalars(query.order_by(InstructionQuestion.id.desc()))]


def get_approved_questions(patient_id: int, stage: str = "opd") -> list[dict]:
    """The ONLY Q&A function the AI should use. Approved rows of this patient AND this stage only."""
    with get_session() as db:
        rows = db.scalars(select(InstructionQuestion).where(
            InstructionQuestion.patient_id == patient_id,
            InstructionQuestion.stage == stage,
            InstructionQuestion.status == "approved",
        ).order_by(InstructionQuestion.id))
        return [{"question": r.question, "answer": r.answer, "language": r.language} for r in rows]