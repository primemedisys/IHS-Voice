from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, Integer, String, Text, false, func, true
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Patient(Base):
    __tablename__ = "patients"

    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200))
    phone_number: Mapped[str] = mapped_column(String(20), unique=True, index=True)  # E.164
    location: Mapped[str | None] = mapped_column(String(200), nullable=True)
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Age stated by the caller (or staff) when no DOB is on record. DOB, when added later,
    # becomes the source of truth and the age is recalculated from it.
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    age_recorded_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    
    # rolled-up record, filled when staff approve the caller
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    
    # Stage 1 (OPD)
    preferred_language: Mapped[str | None] = mapped_column(String(5), nullable=True)  # en / hi / or
    call_opted_out: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    reminder_consent: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true(), nullable=False)
    care_stage: Mapped[str] = mapped_column(String(20), default="opd", server_default="opd", nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
