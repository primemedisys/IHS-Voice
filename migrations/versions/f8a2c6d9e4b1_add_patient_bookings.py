"""Add confirmed patient bookings independently of reminder calls.

Revision ID: f8a2c6d9e4b1
Revises: e6f9c2b7a4d1
"""
from alembic import op
import sqlalchemy as sa

revision = "f8a2c6d9e4b1"
down_revision = "e6f9c2b7a4d1"
branch_labels = None
depends_on = None


def upgrade():
    # Startup may already have created the new tables. Ensure the index exists
    # independently; do not infer confirmed bookings from existing reminders.
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("patient_bookings"):
        op.create_table(
            "patient_bookings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=False),
            sa.Column("source_callback_id", sa.Integer(), sa.ForeignKey("callbacks.id")),
            sa.Column("stage", sa.String(20), nullable=False),
            sa.Column("appointment_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("created_by", sa.String(100)),
            sa.Column("updated_by", sa.String(100)),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    elif "source_callback_id" not in {column["name"] for column in inspector.get_columns("patient_bookings")}:
        op.add_column("patient_bookings", sa.Column("source_callback_id", sa.Integer()))
        if op.get_bind().dialect.name != "sqlite":
            op.create_foreign_key("fk_patient_bookings_source_callback", "patient_bookings",
                                  "callbacks", ["source_callback_id"], ["id"])
    if not inspector.has_table("patient_booking_events"):
        op.create_table(
            "patient_booking_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("patient_bookings.id"), nullable=False),
            sa.Column("action", sa.String(20), nullable=False),
            sa.Column("previous_at", sa.DateTime(timezone=True)),
            sa.Column("appointment_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("previous_status", sa.String(20)),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("actor", sa.String(100)),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    inspector = sa.inspect(op.get_bind())
    booking_indexes = {index["name"] for index in inspector.get_indexes("patient_bookings")}
    if "ix_patient_bookings_patient_id" not in booking_indexes:
        op.create_index("ix_patient_bookings_patient_id", "patient_bookings", ["patient_id"])
    if "uq_patient_bookings_confirmed_at" not in booking_indexes:
        op.create_index("uq_patient_bookings_confirmed_at", "patient_bookings", ["appointment_at"],
                        unique=True, postgresql_where=sa.text("status = 'confirmed'"),
                        sqlite_where=sa.text("status = 'confirmed'"))
    if "uq_patient_bookings_source_callback" not in booking_indexes:
        op.create_index("uq_patient_bookings_source_callback", "patient_bookings",
                        ["source_callback_id"], unique=True)
    if "ix_patient_booking_events_booking_id" not in {i["name"] for i in inspector.get_indexes("patient_booking_events")}:
        op.create_index("ix_patient_booking_events_booking_id", "patient_booking_events", ["booking_id"])


def downgrade():
    # Deliberately do not delete confirmed appointments or their history.
    raise RuntimeError("Booking data must be backed up and migrated before downgrade.")
