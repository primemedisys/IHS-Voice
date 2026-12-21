"""add outbound reminder details

Revision ID: d42f9a18c630
Revises: b3f7c1d84e20
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op  # type: ignore


revision: str = "d42f9a18c630"
down_revision: Union[str, Sequence[str], None] = "b3f7c1d84e20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "appointments",
        sa.Column("scheduled_call_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "appointments",
        sa.Column("patient_age", sa.Integer(), nullable=True),
    )
    op.add_column(
        "appointments",
        sa.Column("injury_details", sa.Text(), nullable=True),
    )
    op.add_column(
        "appointments",
        sa.Column("reminder_message", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_appointments_scheduled_call_at",
        "appointments",
        ["scheduled_call_at"],
        unique=False,
    )


def downgrade() -> None:
    # This removes these fields and their data.
    op.drop_index("ix_appointments_scheduled_call_at", table_name="appointments")
    op.drop_column("appointments", "reminder_message")
    op.drop_column("appointments", "injury_details")
    op.drop_column("appointments", "patient_age")
    op.drop_column("appointments", "scheduled_call_at")