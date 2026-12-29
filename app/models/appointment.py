"""
app/models/appointment.py
─────────────────────────
One row per appointment that should get a reminder call.

Status flow (new rows):
  pending -> calling -> completed   (only after a saved outcome)           
  pending -> expired -> pending (retry later) -> no_answer   (attempts used up)
outcome = what the patient decided: confirmed | reschedule | cancelled | wrong_person
Legacy statuses (confirmed / reschedule / cancelled / unconfirmed) stay valid for old rows.
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        UniqueConstraint("phone", "appointment_at", name="uq_appointment_phone_time"),
        Index("ix_appointments_stage_status_next", "stage", "status", "next_attempt_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    patient_name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str] = mapped_column(String(20), index=True) # E.164
    patient_id: Mapped[int | None] = mapped_column(ForeignKey("patients.id"), nullable=True, index=True)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id"), nullable=True, index=True)
    stage: Mapped[str] = mapped_column(String(20), default="opd", server_default="opd")   # opd | pre_op | post_op
    care_episode_id: Mapped[int | None] = mapped_column(ForeignKey("care_episodes.id"), nullable=True)
    surgery_plan_id: Mapped[int | None] = mapped_column(ForeignKey("surgery_plans.id"), nullable=True)
    appointment_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    
    scheduled_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    patient_age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    injury_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    reminder_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    
    language: Mapped[str | None] = mapped_column(String(5), nullable=True)      # en / hi / or (optional)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    call_uuid: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    feeling_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    recording_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    
    updated_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())