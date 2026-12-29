"""
One care episode = one period a patient spends in a surgical stage (pre_op or post_op).
OPD has no episode. A patient may have only ONE active episode at a time (partial unique index).
Closed episodes are kept forever as history.
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class CareEpisode(Base):
    __tablename__ = "care_episodes"
    __table_args__ = (
        Index(
            "uq_care_episode_one_active_per_patient", "patient_id",
            unique=True, postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    stage: Mapped[str] = mapped_column(String(20))                      # pre_op | post_op
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active", index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
