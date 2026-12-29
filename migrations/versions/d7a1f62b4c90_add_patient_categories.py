"""Add staff-defined patient categories.

Revision ID: d7a1f62b4c90
Revises: c6e20b71f493
"""
from alembic import op
import sqlalchemy as sa

revision = "d7a1f62b4c90"
down_revision = "c6e20b71f493"
branch_labels = None
depends_on = None


def upgrade():
    # The app's existing create_all startup can have created these tables first.
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("patient_categories"):
        op.create_table(
            "patient_categories",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("uq_patient_categories_name_lower", "patient_categories", [sa.text("lower(name)")], unique=True)
    if not inspector.has_table("patient_category_links"):
        op.create_table(
            "patient_category_links",
            sa.Column("category_id", sa.Integer(), sa.ForeignKey("patient_categories.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_patient_category_links_patient_id", "patient_category_links", ["patient_id"])


def downgrade():
    op.drop_table("patient_category_links")
    op.drop_table("patient_categories")
