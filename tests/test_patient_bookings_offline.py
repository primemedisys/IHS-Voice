"""Appointment and voice-context checks against an isolated in-memory database."""
import unittest
import importlib
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.appointment import Appointment
from app.models.callback import Callback
from app.models.care_episode import CareEpisode
from app.models.caller import Caller
from app.models.call_logs import CallLog
from app.models.call_summary import CallSummary
from app.models.inbound_inquiry import InboundInquiry
from app.models.patient import Patient
from app.models.patient_booking import PatientBooking, PatientBookingEvent
from app.services.shared import caller_decisions, patient_bookings as bookings, patient_context
from app.agent.identity import nodes as identity
from app.routes.v1 import staff
from app.routes.v1.appointments import _require_key


class BookingTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        for table in (Patient.__table__, Caller.__table__, InboundInquiry.__table__, Callback.__table__, CallLog.__table__,
                      CallSummary.__table__, Appointment.__table__, CareEpisode.__table__,
                      PatientBooking.__table__, PatientBookingEvent.__table__):
            table.create(self.engine, checkfirst=True)
        self.now = datetime.now(timezone.utc)
        self.first = (self.now + timedelta(days=5)).replace(second=0, microsecond=0)
        self.second = self.first + timedelta(minutes=30)
        with Session(self.engine) as db:
            db.add_all([
                Patient(id=1, full_name="Test One", phone_number="+919812345670", care_stage="opd"),
                Patient(id=2, full_name="Test Two", phone_number="+919812345671", care_stage="opd"),
            ])
            db.commit()

        @contextmanager
        def get_session():
            with Session(self.engine, expire_on_commit=False) as db:
                try:
                    yield db
                    db.commit()
                except Exception:
                    db.rollback()
                    raise

        self.get_session = get_session
        self.patches = [
            patch.object(bookings, "get_session", get_session),
            patch.object(patient_context, "get_session", get_session),
            patch.object(caller_decisions, "get_session", get_session),
        ]
        for item in self.patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in reversed(self.patches)])
        self.addCleanup(self.engine.dispose)

    def test_create_duplicate_reschedule_history_and_status(self):
        first = bookings.create_booking(1, self.first, "opd", "Assistant")
        self.assertEqual(first["status"], "confirmed")
        self.assertEqual(first["patient_id"], 1)
        with self.assertRaises(bookings.BookingError) as error:
            bookings.create_booking(2, self.first, "opd", "Assistant")
        self.assertEqual(error.exception.status, 409)
        other = bookings.create_booking(2, self.second, "opd", "Assistant")
        changed = bookings.change_booking(first["id"], "reschedule", self.first + timedelta(hours=1), "Doctor")
        self.assertEqual(changed["status"], "confirmed")
        events = bookings.list_history(first["id"])
        self.assertEqual([x["action"] for x in events], ["created", "reschedule"])
        self.assertIsNotNone(events[1]["previous_at"])
        self.assertEqual(bookings.change_booking(other["id"], "cancel", None, "Assistant")["status"], "cancelled")
        self.assertEqual(bookings.change_booking(first["id"], "complete", None, "Assistant")["status"], "completed")
        self.assertIsNone(patient_context.next_appointment(1))
        with self.assertRaises(bookings.BookingError):
            bookings.change_booking(first["id"], "reschedule", self.first, "Assistant")

    def test_verified_context_uses_only_confirmed_bookings_not_reminders(self):
        with Session(self.engine) as db:
            db.add(Appointment(patient_id=1, patient_name="Test One", phone="+919812345670",
                               stage="opd", appointment_at=self.first, status="pending"))
            db.commit()
        self.assertIsNone(patient_context.next_appointment(1, "opd"))
        row = bookings.create_booking(1, self.second, "opd", "Assistant")
        self.assertIsNotNone(patient_context.next_appointment(1, "opd"))
        self.assertIsNone(patient_context.next_appointment(1, "post_op"))
        self.assertEqual(bookings.change_booking(row["id"], "cancel", None, "Assistant")["status"], "cancelled")
        self.assertIsNone(patient_context.next_appointment(1))

    def test_active_matching_reminder_blocks_booking_changes(self):
        row = bookings.create_booking(1, self.first, "opd", "Assistant")
        with Session(self.engine) as db:
            reminder = Appointment(patient_id=1, patient_name="Test One", phone="+919812345670",
                                   stage="opd", appointment_at=self.first, status="pending")
            db.add(reminder)
            db.commit()
            reminder_id = reminder.id
        for action in ("cancel", "complete", "reschedule"):
            with self.assertRaises(bookings.BookingError) as error:
                bookings.change_booking(row["id"], action, self.second if action == "reschedule" else None, "Assistant")
            self.assertIn("reminder", str(error.exception).lower())
        with Session(self.engine) as db:
            db.get(Appointment, reminder_id).status = "cancelled"
            db.commit()
        self.assertEqual(bookings.change_booking(row["id"], "reschedule", self.second, "Assistant")["status"], "confirmed")

    def test_invalid_or_past_date_and_unknown_patient(self):
        with self.assertRaises(bookings.BookingError):
            bookings.create_booking(1, datetime(2035, 1, 1), "opd", "Assistant")
        with self.assertRaises(bookings.BookingError):
            bookings.create_booking(1, self.now - timedelta(days=1), "opd", "Assistant")
        with self.assertRaises(bookings.BookingError) as error:
            bookings.create_booking(999, self.first, "opd", "Assistant")
        self.assertEqual(error.exception.status, 404)

    def test_lookup_failure_is_not_reported_as_no_appointment(self):
        with patch.object(identity.patient_context, "next_appointment", side_effect=RuntimeError("database unavailable")), \
             patch.object(identity, "current_language", return_value="en"):
            result = identity._appointment_line(1, "Test")
        self.assertIn("cannot check", result.lower())
        self.assertNotIn("no appointment", result.lower())

    def test_approving_caller_does_not_complete_appointment_request(self):
        with Session(self.engine) as db:
            caller = Caller(id=5, phone="+919812345670", name="Test One", status="open")
            db.add(caller)
            db.add_all([
                Callback(call_id="request", caller_id=5, phone=caller.phone, issue="Appointment",
                         urgency="routine", status="pending", reason="appointment_request"),
                Callback(call_id="routine", caller_id=5, phone=caller.phone, issue="Other",
                         urgency="routine", status="pending", reason="inbound_callback"),
            ])
            db.commit()
        caller_decisions.approve_caller(5, updated_by="Assistant")
        with Session(self.engine) as db:
            rows = {row.call_id: row.status for row in db.scalars(select(Callback))}
        self.assertEqual(rows, {"request": "pending", "routine": "approved"})

    def test_request_confirmation_is_atomic_and_stays_pending_on_conflict(self):
        with Session(self.engine) as db:
            request = Callback(call_id="request-1", phone="+919812345670",
                               issue="Appointment", urgency="routine",
                               status="pending", reason="appointment_request")
            db.add(request)
            db.commit()
            request_id = request.id
        bookings.create_booking(2, self.first, "opd", "Assistant")
        self.assertEqual([r["id"] for r in bookings.list_requests(1)], [request_id])
        self.assertEqual(bookings.list_requests(2), [])
        with self.assertRaises(bookings.BookingError):
            bookings.create_booking(1, self.first, "opd", "Assistant", request_id)
        with Session(self.engine) as db:
            self.assertEqual(db.get(Callback, request_id).status, "pending")
        result = bookings.create_booking(1, self.second, "opd", "Assistant", request_id)
        self.assertEqual(result["source_callback_id"], request_id)
        self.assertEqual(bookings.list_requests(1), [])
        with Session(self.engine) as db:
            self.assertEqual(db.get(Callback, request_id).status, "approved")
        with self.assertRaises(bookings.BookingError):
            bookings.create_booking(1, self.second + timedelta(hours=1), "opd", "Assistant", request_id)

    def test_request_slot_is_formatted_in_english_without_changing_original(self):
        original = "ସୋମବାର, 28 ଡିସେମ୍ବର, 6 PM"
        with Session(self.engine) as db:
            db.add(InboundInquiry(call_id="english-slot", phone="+919812345670",
                                  preferred_date=date(2026, 12, 28), preferred_time="18:00"))
            db.add(Callback(call_id="english-slot", phone="+919812345670", issue="Appointment",
                            urgency="routine", status="pending", reason="appointment_request",
                            preferred_slot=original))
            db.commit()
        for row in (bookings.list_requests(1)[0], bookings.list_pending_requests()[0]):
            self.assertEqual(row["preferred_slot_en"], "Monday, 28 December, 6 PM")
            self.assertEqual(row["preferred_slot"], original)

    def test_unstructured_request_keeps_original_without_guessing(self):
        with Session(self.engine) as db:
            db.add(Callback(call_id="unstructured-slot", phone="+919812345670", issue="Appointment",
                            urgency="routine", status="pending", reason="appointment_request",
                            preferred_slot="Caller will confirm later"))
            db.commit()
        row = bookings.list_requests(1)[0]
        self.assertIsNone(row["preferred_slot_en"])
        self.assertEqual(row["preferred_slot"], "Caller will confirm later")

    def test_request_remains_linked_when_patient_phone_changes(self):
        with Session(self.engine) as db:
            db.add(Caller(id=9, phone="+919812345679", name="Test One", patient_id=1))
            request = Callback(call_id="request-old-phone", caller_id=9, phone="+919812345679",
                               issue="Appointment", urgency="routine", status="pending",
                               reason="appointment_request")
            db.add(request)
            db.commit()
            request_id = request.id
        self.assertEqual([r["id"] for r in bookings.list_requests(1)], [request_id])
        self.assertEqual(bookings.create_booking(1, self.first, "opd", "Assistant",
                                                request_id)["source_callback_id"], request_id)

    def test_linked_request_cannot_be_assigned_to_another_patient(self):
        with Session(self.engine) as db:
            db.add(Caller(id=10, phone="+919812345678", name="Test Two", patient_id=2))
            request = Callback(call_id="request-other", caller_id=10, phone="+919812345670",
                               issue="Appointment", urgency="routine", status="pending",
                               reason="appointment_request")
            db.add(request)
            db.commit()
            request_id = request.id
        self.assertEqual(bookings.list_requests(1), [])
        with self.assertRaises(bookings.BookingError):
            bookings.create_booking(1, self.first, "opd", "Assistant", request_id)
        self.assertEqual([r["id"] for r in bookings.list_requests(2)], [request_id])

    def test_staff_api_create_conflict_list_and_cancel(self):
        app = FastAPI()
        app.include_router(staff.router)
        app.dependency_overrides[_require_key] = lambda: None
        with TestClient(app) as client:
            body = {"appointment_at": self.first.isoformat(), "stage": "opd", "updated_by": "Assistant"}
            result = client.post("/staff/patients/1/bookings", json=body)
            self.assertEqual(result.status_code, 201, result.text)
            booking_id = result.json()["id"]
            self.assertEqual(client.post("/staff/patients/2/bookings", json=body).status_code, 409)
            self.assertEqual(len(client.get("/staff/patients/1/bookings").json()), 1)
            self.assertEqual(client.patch(f"/staff/bookings/{booking_id}",
                             json={"action": "cancel", "updated_by": "Assistant"}).json()["status"], "cancelled")
            self.assertEqual(len(client.get(f"/staff/bookings/{booking_id}/history").json()), 2)

    def test_calendar_add_accepts_all_stages_and_keeps_patient_stage_consistent(self):
        from app.services.shared import stages as stage_service
        expected = []
        for i, stage in enumerate(("opd", "pre_op", "post_op")):
            row = bookings.create_booking_for_person(
                f"Person {stage}", f"981234560{i}", self.first + timedelta(hours=2 + i), stage, "Assistant")
            self.assertEqual(row["stage"], stage)
            self.assertTrue(row["patient_created"])
            with patch.object(stage_service, "get_session", self.get_session):
                self.assertEqual(stage_service.check_consistency(row["patient_id"]), [])
            expected.append(row["id"])
        rows = bookings.list_bookings_range(self.first + timedelta(hours=1), self.first + timedelta(hours=6))
        self.assertEqual([(r["id"], r["stage"]) for r in rows],
                         list(zip(expected, ("opd", "pre_op", "post_op"))))
        with self.assertRaises(bookings.BookingError):
            bookings.create_booking_for_person("Bad Stage", "9812345609", self.first + timedelta(hours=9), "billing", "Assistant")

    def test_calendar_add_by_person_range_and_pending_requests(self):
        first = bookings.create_booking_for_person("New Person", "098765 43210", self.first, "opd", "Assistant")
        self.assertTrue(first["patient_created"])
        self.assertEqual(first["patient_name"], "New Person")
        self.assertEqual(first["phone"], "+919876543210")
        again = bookings.create_booking_for_person("Another Name", "+919876543210", self.second, None, "Assistant")
        self.assertFalse(again["patient_created"])
        self.assertEqual(again["patient_name"], "New Person")  # existing patient identity kept
        self.assertEqual(again["patient_id"], first["patient_id"])
        with self.assertRaises(bookings.BookingError):
            bookings.create_booking_for_person("Bad Phone", "123", self.second + timedelta(hours=1), "opd", "Assistant")
        with self.assertRaises(bookings.BookingError):
            bookings.create_booking_for_person(" ", "+919876543210", self.second + timedelta(hours=1), "opd", "Assistant")
        with self.assertRaises(bookings.BookingError) as error:
            bookings.create_booking_for_person("Dup", "+919811111111", self.first, "opd", "Assistant")
        self.assertEqual(error.exception.status, 409)
        rows = bookings.list_bookings_range(self.first - timedelta(hours=1), self.second + timedelta(hours=1))
        self.assertEqual([r["id"] for r in rows], [first["id"], again["id"]])
        self.assertEqual(rows[0]["patient_name"], "New Person")
        self.assertEqual(bookings.list_bookings_range(self.second + timedelta(hours=1), self.second + timedelta(days=1)), [])
        with self.assertRaises(bookings.BookingError):
            bookings.list_bookings_range(self.first, self.first)
        with self.assertRaises(bookings.BookingError):
            bookings.list_bookings_range(datetime(2035, 1, 1), datetime(2035, 3, 1))
        with self.assertRaises(bookings.BookingError):
            bookings.list_bookings_range(datetime(2035, 1, 1), datetime(2035, 1, 2, tzinfo=timezone.utc))

        with Session(self.engine) as db:
            db.add_all([
                Callback(call_id="known", phone="+919812345670", issue="Appointment", urgency="routine",
                         status="pending", reason="appointment_request", preferred_slot="Monday morning"),
                Callback(call_id="unknown", phone="+919800000000", name="Walk In", issue="Appointment",
                         urgency="routine", status="pending", reason="appointment_request"),
                Callback(call_id="done", phone="+919812345671", issue="Appointment", urgency="routine",
                         status="approved", reason="appointment_request"),
                Callback(call_id="other", phone="+919812345672", issue="Other", urgency="routine",
                         status="pending", reason="inbound_callback"),
            ])
            db.commit()
        pending = bookings.list_pending_requests()
        self.assertEqual({r["patient_id"] for r in pending}, {1, None})
        known = next(r for r in pending if r["patient_id"] == 1)
        self.assertEqual((known["name"], known["preferred_slot"]), ("Test One", "Monday morning"))
        unknown = next(r for r in pending if r["patient_id"] is None)
        self.assertEqual((unknown["name"], unknown["phone"]), ("Walk In", "+919800000000"))

        app = FastAPI()
        app.include_router(staff.router)
        app.dependency_overrides[_require_key] = lambda: None
        with TestClient(app) as client:
            params = {"start": (self.first - timedelta(hours=1)).isoformat(), "end": (self.second + timedelta(hours=1)).isoformat()}
            listed = client.get("/staff/bookings", params=params)
            self.assertEqual(listed.status_code, 200, listed.text)
            self.assertEqual(len(listed.json()), 2)
            self.assertEqual(client.get("/staff/bookings", params={"start": params["start"], "end": params["start"]}).status_code, 400)
            third = self.second + timedelta(minutes=15)
            created = client.post("/staff/bookings", json={
                "name": "Calendar Person", "phone": "98123 45699", "appointment_at": third.isoformat(),
                "stage": "opd", "updated_by": "Assistant",
            })
            self.assertEqual(created.status_code, 201, created.text)
            self.assertTrue(created.json()["patient_created"])
            self.assertEqual(created.json()["phone"], "+919812345699")
            self.assertEqual(client.post("/staff/bookings", json={
                "name": "Dup", "phone": "98123 45698", "appointment_at": third.isoformat(), "stage": "opd",
            }).status_code, 409)
            self.assertEqual(client.post("/staff/bookings", json={
                "name": "Past", "phone": "98123 45697", "appointment_at": self.now.isoformat(), "stage": "opd",
            }).status_code, 400)
            reqs = client.get("/staff/booking-requests")
            self.assertEqual(reqs.status_code, 200, reqs.text)
            self.assertEqual(len(reqs.json()), 2)


class BookingMigrationTests(unittest.TestCase):
    def test_fresh_and_already_created_tables(self):
        engine = create_engine("sqlite://")
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE patients (id INTEGER PRIMARY KEY)")
            migration = importlib.import_module("migrations.versions.f8a2c6d9e4b1_add_patient_bookings")
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
            names = set(__import__("sqlalchemy").inspect(conn).get_table_names())
        self.assertTrue({"patient_bookings", "patient_booking_events"} <= names)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
