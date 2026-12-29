"""Add manually entered assistant notes to inbound call logs.

Revision ID: b84f12c9e6a3
Revises: a9c3e5f17b62
"""
from alembic import op
import sqlalchemy as sa

revision = "b84f12c9e6a3"
down_revision = "a9c3e5f17b62"
branch_labels = None
depends_on = None


def upgrade():
    if "assistant_notes" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("call_logs")}:
        op.add_column("call_logs", sa.Column("assistant_notes", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("call_logs", "assistant_notes")
