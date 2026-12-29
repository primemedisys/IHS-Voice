"""add patient reminder consent

Revision ID: d5e8b1a4c2f6
Revises: c9d4e2f7a1b3

Additive only: one boolean column on patients. Existing patients default to
consented so current reminders keep working; staff can switch consent off.
Downgrade removes only what this revision added.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op  # type: ignore


revision: str = "d5e8b1a4c2f6"
down_revision: Union[str, Sequence[str], None] = "c9d4e2f7a1b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    if not _has_column("patients", "reminder_consent"):
        op.add_column(
            "patients",
            sa.Column("reminder_consent", sa.Boolean(), nullable=False, server_default=sa.true()),
        )


def downgrade() -> None:
    op.drop_column("patients", "reminder_consent")
