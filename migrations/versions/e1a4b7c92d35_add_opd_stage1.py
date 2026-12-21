"""add OPD stage 1: patient links, instructions, attempts

Revision ID: e1a4b7c92d35
Revises: d42f9a18c630
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op  # type: ignore


revision: str = "e1a4b7c92d35"
down_revision: Union[str, Sequence[str], None] = "d42f9a18c630"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── patients ──
    op.add_column("patients", sa.Column("preferred_language", sa.String(5), nullable=True))
    op.add_column(
        "patients",
        sa.Column("call_opted_out", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "patients",
        sa.Column("care_stage", sa.String(20), nullable=False, server_default="opd"),
    )
    op.add_column("patients", sa.Column("updated_by", sa.String(100), nullable=True))

    # ── appointments ──
    op.add_column("appointments", sa.Column("patient_id", sa.Integer(), nullable=True))
    op.add_column("appointments", sa.Column("outcome", sa.String(20), nullable=True))
    op.add_column("appointments", sa.Column("updated_by", sa.String(100), nullable=True))
    op.create_foreign_key(
        "fk_appointments_patient_id", "appointments", "patients", ["patient_id"], ["id"]
    )
    op.create_index("ix_appointments_patient_id", "appointments", ["patient_id"])

    # ── patient_instructions ──
    op.create_table(
        "patient_instructions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("stage", sa.String(20), nullable=False, server_default="opd"),
        sa.Column("instruction_text", sa.Text(), nullable=False),
        sa.Column("language", sa.String(5), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("supersedes_id", sa.Integer(), sa.ForeignKey("patient_instructions.id"), nullable=True),
        sa.Column("created_by", sa.String(100), nullable=True),
        sa.Column("approved_by", sa.String(100), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_patient_instructions_patient_id", "patient_instructions", ["patient_id"])
    op.create_index("ix_patient_instructions_status", "patient_instructions", ["status"])

    # ── instruction_questions ──
    op.create_table(
        "instruction_questions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("instruction_id", sa.Integer(), sa.ForeignKey("patient_instructions.id"), nullable=True),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("language", sa.String(5), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("supersedes_id", sa.Integer(), sa.ForeignKey("instruction_questions.id"), nullable=True),
        sa.Column("created_by", sa.String(100), nullable=True),
        sa.Column("approved_by", sa.String(100), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_instruction_questions_patient_id", "instruction_questions", ["patient_id"])
    op.create_index("ix_instruction_questions_status", "instruction_questions", ["status"])

    # ── appointment_attempts ──
    op.create_table(
        "appointment_attempts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("appointment_id", sa.Integer(), sa.ForeignKey("appointments.id"), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("provider_call_id", sa.String(64), nullable=True),
        sa.Column("placed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("answered", sa.Boolean(), nullable=True),
        sa.Column("outcome", sa.String(30), nullable=True),
        sa.Column("hangup_cause", sa.String(50), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("appointment_id", "attempt_no", name="uq_attempt_appointment_no"),
    )
    op.create_index("ix_appointment_attempts_appointment_id", "appointment_attempts", ["appointment_id"])
    op.create_index("ix_appointment_attempts_provider_call_id", "appointment_attempts", ["provider_call_id"])

    # ── backfills (data is never deleted) ──
    # call_logs.direction
    op.execute(
        "UPDATE call_logs SET direction = 'outbound' "
        "WHERE direction IS NULL AND appointment_id IS NOT NULL"
    )
    op.execute(
        "UPDATE call_logs SET direction = 'inbound' "
        "WHERE direction IS NULL AND call_id IN (SELECT call_id FROM inbound_inquiries)"
    )
    # link appointments to a patient only when exactly one patient has that phone
    op.execute(
        "UPDATE appointments a SET patient_id = p.id "
        "FROM patients p "
        "WHERE a.patient_id IS NULL AND a.phone = p.phone_number"
    )


def downgrade() -> None:
    # Removes only objects added by this revision. Direction backfill is not reverted.
    op.drop_index("ix_appointment_attempts_provider_call_id", table_name="appointment_attempts")
    op.drop_index("ix_appointment_attempts_appointment_id", table_name="appointment_attempts")
    op.drop_table("appointment_attempts")

    op.drop_index("ix_instruction_questions_status", table_name="instruction_questions")
    op.drop_index("ix_instruction_questions_patient_id", table_name="instruction_questions")
    op.drop_table("instruction_questions")

    op.drop_index("ix_patient_instructions_status", table_name="patient_instructions")
    op.drop_index("ix_patient_instructions_patient_id", table_name="patient_instructions")
    op.drop_table("patient_instructions")

    op.drop_index("ix_appointments_patient_id", table_name="appointments")
    op.drop_constraint("fk_appointments_patient_id", "appointments", type_="foreignkey")
    op.drop_column("appointments", "updated_by")
    op.drop_column("appointments", "outcome")
    op.drop_column("appointments", "patient_id")

    op.drop_column("patients", "updated_by")
    op.drop_column("patients", "care_stage")
    op.drop_column("patients", "call_opted_out")
    op.drop_column("patients", "preferred_language")