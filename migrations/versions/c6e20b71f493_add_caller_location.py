"""Add optional caller and patient location.

Revision ID: c6e20b71f493
Revises: b84f12c9e6a3
"""
from alembic import op
import sqlalchemy as sa

revision = "c6e20b71f493"
down_revision = "b84f12c9e6a3"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("callers", "patients", "inbound_inquiries"):
        op.add_column(table, sa.Column("location", sa.String(200), nullable=True))


def downgrade():
    for table in ("inbound_inquiries", "patients", "callers"):
        op.drop_column(table, "location")
