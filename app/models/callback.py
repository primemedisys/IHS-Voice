from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Callback(Base):
    __tablename__ = "callbacks"

    id: Mapped[int] = mapped_column(primary_key=True)
    call_id: Mapped[str] = mapped_column(String(64), index=True)
    caller_id: Mapped[int | None] = mapped_column(ForeignKey("callers.id"), nullable=True, index=True)   # the person
    
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    phone: Mapped[str] = mapped_column(String(20))
    date_of_birth: Mapped[str | None] = mapped_column(String(20), nullable=True)
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    age_recorded_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    issue: Mapped[str] = mapped_column(Text)
    urgency: Mapped[str] = mapped_column(String(20))                 # routine / urgent / emergency
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending / done

    reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # new_patient / urgent_problem / medical_question / receptionist_unavailable / appointment_request / other
    preferred_slot: Mapped[str | None] = mapped_column(Text, nullable=True)  # e.g. 'Monday 23 Nov, morning' (a request)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())