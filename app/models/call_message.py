from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class CallMessage(Base):
    __tablename__ = "call_messages"
    __table_args__ = (UniqueConstraint("call_id", "seq", name="uq_call_messages_call_seq"),)  # a retry can't duplicate a line

    id: Mapped[int] = mapped_column(primary_key=True)
    call_id: Mapped[str] = mapped_column(String(64), index=True)
    caller_id: Mapped[int | None] = mapped_column(ForeignKey("callers.id"), nullable=True, index=True)
    phone: Mapped[str] = mapped_column(String(20), index=True)

    role: Mapped[str] = mapped_column(String(10))                      # 'caller' or 'bot'
    text: Mapped[str] = mapped_column(Text)                            # as spoken, never edited
    text_en: Mapped[str | None] = mapped_column(Text, nullable=True)   # English copy, filled after the call
    language: Mapped[str | None] = mapped_column(String(10), nullable=True)   # en / hi / or
    seq: Mapped[int] = mapped_column(Integer)                          # order inside the call: 1, 2, 3 ...

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())