"""
app/models/bot_config.py
────────────────────────
What the bot is allowed to say, stored in the database instead of a JSON file.

One row per file that used to live in /data:
    clinic_info | doctor_answers | emergency_rules | fixed_replies

A doctor's edit is written here, the in-memory copy is cleared, and the next
call already speaks the new text. No restart, no redeploy.
"""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class BotConfig(Base):
    """The current value of one config file. This row is the source of truth."""

    __tablename__ = "bot_config"

    key: Mapped[str] = mapped_column(Text, primary_key=True)      # clinic_info | doctor_answers | ...
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)    # the whole file content
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    updated_by: Mapped[str | None] = mapped_column(Text, nullable=True)   # who saved it
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class BotConfigHistory(Base):
    """The previous value of every save: who changed what, when, and what it was before."""

    __tablename__ = "bot_config_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(Text, index=True)
    version: Mapped[int] = mapped_column(Integer)                  # the version that was replaced
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)      # what it looked like before
    changed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())