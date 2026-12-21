"""Preserve opted-out patients when consolidating reminder permissions.

Revision ID: e6f9c2b7a4d1
Revises: d5e8b1a4c2f6
"""
from alembic import op
import sqlalchemy as sa

revision = "e6f9c2b7a4d1"
down_revision = "d5e8b1a4c2f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    patients = sa.table(
        "patients",
        sa.column("call_opted_out", sa.Boolean()),
        sa.column("reminder_consent", sa.Boolean()),
    )
    # An earlier opt-out always wins. Never turn a blocked patient into an allowed one.
    op.execute(patients.update().where(patients.c.call_opted_out.is_(True)).values(reminder_consent=False))
    # Keep the legacy flag synchronized for older clients and code.
    op.execute(patients.update().values(call_opted_out=~patients.c.reminder_consent))


def downgrade() -> None:
    # The previous, independent values cannot be reconstructed safely.
    pass
