"""add stage 2: care episodes, surgery plans, stage on appointments and Q&A

Revision ID: f2b8c4d6e1a7
Revises: e1a4b7c92d35

Additive only: no existing row is changed except by a default of 'opd' on the new stage columns.
Downgrade removes only what this revision added.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op  # type: ignore


revision: str = "f2b8c4d6e1a7"
down_revision: Union[str, Sequence[str], None] = "e1a4b7c92d35"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    # The app can create brand-new tables on startup (create_all); skip a table that already exists.
    if not _has_table("care_episodes"):
        op.create_table(
            "care_episodes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=False),
            sa.Column("stage", sa.String(20), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="active"),
            sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_by", sa.String(100), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_care_episodes_patient_id", "care_episodes", ["patient_id"])
        op.create_index("ix_care_episodes_status", "care_episodes", ["status"])
        op.create_index(
            "uq_care_episode_one_active_per_patient", "care_episodes", ["patient_id"],
            unique=True, postgresql_where=sa.text("status = 'active'"),
        )

    if not _has_table("surgery_plans"):
        op.create_table(
            "surgery_plans",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("care_episode_id", sa.Integer(), sa.ForeignKey("care_episodes.id"), nullable=False, unique=True),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=False),
            sa.Column("procedure_name", sa.String(200), nullable=False),
            sa.Column("planned_date", sa.Date(), nullable=True),
            sa.Column("actual_date", sa.Date(), nullable=True),
            sa.Column("surgeon", sa.String(200), nullable=True),
            sa.Column("hospital", sa.String(200), nullable=True),
            sa.Column("status", sa.String(20), nullable=False, server_default="planned"),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_by", sa.String(100), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_surgery_plans_patient_id", "surgery_plans", ["patient_id"])

    # appointments: which stage a reminder belongs to (every existing row is OPD)
    op.add_column("appointments", sa.Column("stage", sa.String(20), nullable=False, server_default="opd"))
    op.add_column("appointments", sa.Column("care_episode_id", sa.Integer(), nullable=True))
    op.add_column("appointments", sa.Column("surgery_plan_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_appointments_care_episode_id", "appointments", "care_episodes", ["care_episode_id"], ["id"])
    op.create_foreign_key("fk_appointments_surgery_plan_id", "appointments", "surgery_plans", ["surgery_plan_id"], ["id"])
    op.create_index("ix_appointments_stage_status_next", "appointments", ["stage", "status", "next_attempt_at"])

    # instruction_questions: stage (patient_instructions.stage already exists from Stage 1)
    op.add_column("instruction_questions", sa.Column("stage", sa.String(20), nullable=False, server_default="opd"))
    op.create_index("ix_instruction_questions_stage", "instruction_questions", ["stage"])


def downgrade() -> None:
    op.drop_index("ix_instruction_questions_stage", table_name="instruction_questions")
    op.drop_column("instruction_questions", "stage")

    op.drop_index("ix_appointments_stage_status_next", table_name="appointments")
    op.drop_constraint("fk_appointments_surgery_plan_id", "appointments", type_="foreignkey")
    op.drop_constraint("fk_appointments_care_episode_id", "appointments", type_="foreignkey")
    op.drop_column("appointments", "surgery_plan_id")
    op.drop_column("appointments", "care_episode_id")
    op.drop_column("appointments", "stage")

    op.drop_index("ix_surgery_plans_patient_id", table_name="surgery_plans")
    op.drop_table("surgery_plans")

    op.drop_index("uq_care_episode_one_active_per_patient", table_name="care_episodes")
    op.drop_index("ix_care_episodes_status", table_name="care_episodes")
    op.drop_index("ix_care_episodes_patient_id", table_name="care_episodes")
    op.drop_table("care_episodes")
