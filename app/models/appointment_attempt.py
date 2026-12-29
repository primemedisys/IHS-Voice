"""
app/models/appointment_attempt.py
──────────────────────────────────
One row per outbound reminder call attempt (including calls nobody answered).
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AppointmentAttempt(Base):
    __tablename__ = "appointment_attempts"
    __table_args__ = (
        UniqueConstraint("appointment_id", "attempt_no", name="uq_attempt_appointment_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    appointment_id: Mapped[int] = mapped_column(ForeignKey("appointments.id"), index=True)
    attempt_no: Mapped[int] = mapped_column(Integer)
    provider_call_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    answered: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # no_answer | busy | failed | answered | completed | voicemail
    hangup_cause: Mapped[str | None] = mapped_column(String(50), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
