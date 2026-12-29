"""Staff-confirmed visits, independent of outbound reminder attempts."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class PatientBooking(Base):
    __tablename__ = "patient_bookings"
    __table_args__ = (
        # One clinic slot at an exact time; appointment durations are not modeled yet.
        Index("uq_patient_bookings_confirmed_at", "appointment_at", unique=True,
              postgresql_where=text("status = 'confirmed'"),
              sqlite_where=text("status = 'confirmed'")),
        Index("uq_patient_bookings_source_callback", "source_callback_id", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    source_callback_id: Mapped[int | None] = mapped_column(ForeignKey("callbacks.id"))
    stage: Mapped[str] = mapped_column(String(20), nullable=False)
    appointment_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="confirmed")
    created_by: Mapped[str | None] = mapped_column(String(100))
    updated_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class PatientBookingEvent(Base):
    __tablename__ = "patient_booking_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("patient_bookings.id"), index=True)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    previous_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    appointment_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    actor: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
