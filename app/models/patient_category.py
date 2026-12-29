"""Staff-defined labels for confirmed patients, independent of care stage."""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class PatientCategory(Base):
    __tablename__ = "patient_categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("uq_patient_categories_name_lower", func.lower(name), unique=True),)


class PatientCategoryLink(Base):
    __tablename__ = "patient_category_links"

    category_id: Mapped[int] = mapped_column(
        ForeignKey("patient_categories.id", ondelete="CASCADE"), primary_key=True
    )
    patient_id: Mapped[int] = mapped_column(
        ForeignKey("patients.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_patient_category_links_patient_id", "patient_id"),)
