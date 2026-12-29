"""Offline tests; these never place calls or connect to a real database."""
import importlib
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, Session as SqlSession

from app.services.outbound import appointments, campaigns
from app.services.shared import patient_admin
from app.routes.v1.appointments import _resolve_patient_id


class Session:
    def __init__(self, patient, appointment=None):
        self.patient = patient
        self.appointment = appointment

    def get(self, model, key):
        return self.patient

    def scalar(self, query):
        return self.appointment

    def flush(self):
        pass


@contextmanager
def session_for(session):
    yield session


def patient(consent=True, opted_out=False):
    return SimpleNamespace(
        id=1, full_name="Test", phone_number="+919812345678", date_of_birth=None,
        preferred_language="en", call_opted_out=opted_out, reminder_consent=consent,
        care_stage="opd", notes=None, summary=None, updated_by=None,
    )


class ConsentTests(unittest.TestCase):
    def test_migration_preserves_all_blocked_patients(self):
        migration = importlib.import_module(
            "migrations.versions.e6f9c2b7a4d1_unify_reminder_consent"
        )
        engine = sa.create_engine("sqlite://")
        metadata = sa.MetaData()
        table = sa.Table(
            "patients", metadata, sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("reminder_consent", sa.Boolean, nullable=False),
            sa.Column("call_opted_out", sa.Boolean, nullable=False),
        )
        metadata.create_all(engine)
        with engine.begin() as db:
            db.execute(table.insert(), [
                {"id": 1, "reminder_consent": True, "call_opted_out": False},
                {"id": 2, "reminder_consent": True, "call_opted_out": True},
                {"id": 3, "reminder_consent": False, "call_opted_out": False},
                {"id": 4, "reminder_consent": False, "call_opted_out": True},
            ])
            with patch.object(migration.op, "execute", side_effect=db.execute):
                migration.upgrade()
                migration.upgrade()
            rows = db.execute(sa.select(table).order_by(table.c.id)).all()
        self.assertEqual([(r.reminder_consent, r.call_opted_out) for r in rows],
                         [(True, False), (False, True), (False, True), (False, True)])

    def test_checkbox_and_legacy_updates_keep_both_flags_consistent(self):
        p = patient(True, True)
        session = Session(p)
        with patch.object(patient_admin, "get_session", side_effect=lambda: session_for(session)):
            patient_admin.update_patient(1, {"reminder_consent": False}, "test")
            self.assertEqual((p.reminder_consent, p.call_opted_out), (False, True))
            patient_admin.update_patient(1, {"reminder_consent": True}, "test")
            self.assertEqual((p.reminder_consent, p.call_opted_out), (True, False))
            patient_admin.update_patient(1, {"call_opted_out": True}, "legacy")
            self.assertEqual((p.reminder_consent, p.call_opted_out), (False, True))
            with self.assertRaises(ValueError):
                patient_admin.update_patient(1, {"reminder_consent": True, "call_opted_out": True}, "test")

    def test_call_now_requires_saved_consent_and_patient_link(self):
        appointment = SimpleNamespace(
            patient_id=1, status="pending", stage="opd", attempts=0,
            id=4, patient_name="Test", phone="+919812345678",
        )
        for p in (None, patient(False, False), patient(True, True)):
            session = Session(p, appointment)
            with patch.object(appointments, "get_session", side_effect=lambda: session_for(session)):
                self.assertIsNone(appointments.claim_one(4))
            self.assertEqual(appointment.status, "pending")

        p = patient(True, False)
        session = Session(p, appointment)
        with patch.object(appointments, "get_session", side_effect=lambda: session_for(session)), \
             patch.object(appointments, "_open_attempt"):
            self.assertEqual(appointments.claim_one(4)["id"], 4)
        self.assertEqual(appointment.status, "calling")

    def test_call_now_denies_unlinked_reminders(self):
        appointment = SimpleNamespace(patient_id=None, status="pending")
        session = Session(patient(True, False), appointment)
        with patch.object(appointments, "get_session", side_effect=lambda: session_for(session)):
            self.assertIsNone(appointments.claim_one(4))

    def test_manual_reminder_checks_saved_consent(self):
        for p in (patient(False, False), patient(True, True)):
            with self.assertRaises(ValueError):
                _resolve_patient_id(Session(p), p.phone_number, p.id)
        p = patient(True, False)
        self.assertEqual(_resolve_patient_id(Session(p), p.phone_number, p.id), p.id)

    def test_campaign_blocks_missing_consent(self):
        when = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(campaigns._classify(None, patient(False, False), "opd", when)[0], "no_consent")
        self.assertEqual(campaigns._classify(None, patient(True, True), "opd", when)[0], "opted_out")

    def test_scheduler_only_claims_consented_patients(self):
        class Base(DeclarativeBase):
            pass

        class Patient(Base):
            __tablename__ = "patients"
            id: Mapped[int] = mapped_column(primary_key=True)
            reminder_consent: Mapped[bool]
            call_opted_out: Mapped[bool]

        class Campaign(Base):
            __tablename__ = "campaigns"
            id: Mapped[int] = mapped_column(primary_key=True)
            status: Mapped[str]

        class Appointment(Base):
            __tablename__ = "appointments"
            id: Mapped[int] = mapped_column(primary_key=True)
            patient_id: Mapped[int]
            campaign_id: Mapped[int | None]
            status: Mapped[str]
            appointment_at: Mapped[datetime]
            scheduled_call_at: Mapped[datetime]
            next_attempt_at: Mapped[datetime | None]
            last_attempt_at: Mapped[datetime | None]
            attempts: Mapped[int]
            patient_name: Mapped[str]
            phone: Mapped[str]

        engine = sa.create_engine("sqlite://")
        Base.metadata.create_all(engine)
        past = datetime(2020, 1, 1, tzinfo=timezone.utc)
        future = datetime(2099, 1, 1, tzinfo=timezone.utc)
        with SqlSession(engine) as db:
            for n, (consent, opt_out) in enumerate([(True, False), (False, True), (False, False)], 1):
                db.add(Patient(id=n, reminder_consent=consent, call_opted_out=opt_out))
                db.add(Appointment(id=n, patient_id=n, status="pending", appointment_at=future,
                                   scheduled_call_at=past, attempts=0, patient_name="Test", phone=str(n)))
            db.commit()

        @contextmanager
        def get_session():
            with SqlSession(engine) as db:
                yield db
                db.commit()

        with patch.object(appointments, "Patient", Patient), \
             patch.object(appointments, "Appointment", Appointment), \
             patch.object(appointments, "Campaign", Campaign), \
             patch.object(appointments, "get_session", get_session), \
             patch.object(appointments, "_stage_is_callable_now", return_value=sa.true()), \
             patch.object(appointments, "_open_attempt"), \
             patch.object(appointments.settings, "OUTBOUND_MAX_CONCURRENT", 5):
            self.assertEqual([row["id"] for row in appointments.claim_due(5)], [1])


if __name__ == "__main__":
    unittest.main()
