"""
The surgery plan of ONE care episode (at most one plan per episode).
Written by the doctor. The voice agent only reads it, and only after the caller is verified.
"""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SurgeryPlan(Base):
    __tablename__ = "surgery_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    care_episode_id: Mapped[int] = mapped_column(ForeignKey("care_episodes.id"), unique=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    procedure_name: Mapped[str] = mapped_column(String(200))
    planned_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    actual_date: Mapped[date | None] = mapped_column(Date, nullable=True)      # set when the surgery happened
    surgeon: Mapped[str | None] = mapped_column(String(200), nullable=True)
    hospital: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="planned", server_default="planned")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
