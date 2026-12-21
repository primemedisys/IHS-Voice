"""
app/models/campaign.py
──────────────────────
One row per bulk reminder campaign. A campaign groups the reminders that were
scheduled together (same stage, appointment time and call time), so the clinic
can see the pre-flight counts, cancel the whole batch, and track progress.
"""

from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Campaign(Base):
    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    stage: Mapped[str] = mapped_column(String(20), default="opd", server_default="opd")   # opd | pre_op | post_op
    reminder_message: Mapped[str] = mapped_column(Text)

    appointment_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    scheduled_call_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    language: Mapped[str | None] = mapped_column(String(5), nullable=True)                # en / hi / or

    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active", index=True)
    # active | cancelled | completed

    # Pre-flight counts saved when the campaign was created.
    eligible_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    opted_out_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    no_consent_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    already_scheduled_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    excluded_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    created_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
