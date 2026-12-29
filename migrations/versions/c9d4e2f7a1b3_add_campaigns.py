"""add bulk reminder campaigns

Revision ID: c9d4e2f7a1b3
Revises: f2b8c4d6e1a7

Additive only: a new table and one nullable column on appointments.
Existing reminders keep working and are treated as "no campaign".
Downgrade removes only what this revision added.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op  # type: ignore


revision: str = "c9d4e2f7a1b3"
down_revision: Union[str, Sequence[str], None] = "f2b8c4d6e1a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    # The app can create brand-new tables on startup (create_all); skip a table that already exists.
    if not _has_table("campaigns"):
        op.create_table(
            "campaigns",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(200), nullable=False),
            sa.Column("stage", sa.String(20), nullable=False, server_default="opd"),
            sa.Column("reminder_message", sa.Text(), nullable=False),
            sa.Column("appointment_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("scheduled_call_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("language", sa.String(5), nullable=True),
            sa.Column("status", sa.String(20), nullable=False, server_default="active"),
            sa.Column("eligible_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("opted_out_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("no_consent_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("duplicate_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("already_scheduled_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("excluded_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_by", sa.String(100), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_campaigns_status", "campaigns", ["status"])

    if not _has_column("appointments", "campaign_id"):
        op.add_column("appointments", sa.Column("campaign_id", sa.Integer(), nullable=True))
        op.create_foreign_key(
            "fk_appointments_campaign_id", "appointments", "campaigns", ["campaign_id"], ["id"])
        op.create_index("ix_appointments_campaign_id", "appointments", ["campaign_id"])


def downgrade() -> None:
    op.drop_index("ix_appointments_campaign_id", table_name="appointments")
    op.drop_constraint("fk_appointments_campaign_id", "appointments", type_="foreignkey")
    op.drop_column("appointments", "campaign_id")

    op.drop_index("ix_campaigns_status", table_name="campaigns")
    op.drop_table("campaigns")
