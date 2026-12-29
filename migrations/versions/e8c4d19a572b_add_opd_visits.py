"""Add staff-managed OPD visit tracking.

Revision ID: e8c4d19a572b
Revises: d7a1f62b4c90
"""
from alembic import op
import sqlalchemy as sa

revision = "e8c4d19a572b"
down_revision = "d7a1f62b4c90"
branch_labels = None
depends_on = None


def upgrade():
    # Existing app startup may already have created this table via create_all.
    if sa.inspect(op.get_bind()).has_table("opd_visits"):
        return
    op.create_table(
        "opd_visits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("started_by", sa.String(100)),
        sa.Column("completed_by", sa.String(100)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_opd_visits_patient_id", "opd_visits", ["patient_id"])
    op.create_index("uq_opd_visits_one_active", "opd_visits", ["patient_id"], unique=True,
                    postgresql_where=sa.text("status = 'active'"),
                    sqlite_where=sa.text("status = 'active'"))


def downgrade():
    op.drop_table("opd_visits")
