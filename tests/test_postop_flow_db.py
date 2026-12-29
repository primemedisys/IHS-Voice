"""
The post-op recovery flow against the TEST database (Docker Postgres). Never run against production.
Run: python tests/test_postop_flow_db.py

Covers what the offline tests cannot:
  - the post-op call brief built from the real database (actual surgery date + patient language)
  - a post-op reminder being rescheduled but never moved to another stage
  - the real post-op outbound script writing the check-in report, the outcome and the clinic task
    (callbacks) to the database

Creates throw-away patients (+9199999000[9x]) and removes everything it created.
No phone call is ever placed: only the database parts are exercised.
"""

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import HumanMessage  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.agent.reminders import graph as g  # noqa: E402
from app.agent.reminders import postop  # noqa: E402
from app.agent.shared.loader import set_reply_language  # noqa: E402
from app.config import settings  # noqa: E402
from app.database import get_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models.appointment import Appointment  # noqa: E402
from app.models.appointment_attempt import AppointmentAttempt  # noqa: E402
from app.models.callback import Callback  # noqa: E402
from app.models.care_episode import CareEpisode  # noqa: E402
from app.models.patient import Patient  # noqa: E402
from app.models.surgery_plan import SurgeryPlan  # noqa: E402
from app.services.outbound import appointments as svc  # noqa: E402

if not settings.ADMIN_API_KEY:
    settings.ADMIN_API_KEY = "test-key"
H = {"X-API-Key": settings.ADMIN_API_KEY}
PHONES = ["+919999900093", "+919999900094"]
CALL = "postop-flow-db-test"
client = TestClient(app)


def _cleanup():
    with get_session() as db:
        ids = list(db.scalars(select(Patient.id).where(Patient.phone_number.in_(PHONES))))
        appt_ids = list(db.scalars(select(Appointment.id).where(Appointment.phone.in_(PHONES))))
        if appt_ids:
            db.execute(delete(AppointmentAttempt).where(AppointmentAttempt.appointment_id.in_(appt_ids)))
        db.execute(delete(Appointment).where(Appointment.phone.in_(PHONES)))
        db.execute(delete(Callback).where(Callback.phone.in_(PHONES)))
        if ids:
            db.execute(delete(SurgeryPlan).where(SurgeryPlan.patient_id.in_(ids)))
            db.execute(delete(CareEpisode).where(CareEpisode.patient_id.in_(ids)))
            db.execute(delete(Patient).where(Patient.id.in_(ids)))


def _patient(phone: str, language: str | None = None) -> int:
    with get_session() as db:
        p = Patient(full_name="Post Op Flow Test", phone_number=phone, date_of_birth=date(1990, 1, 1),
                    preferred_language=language)
        db.add(p)
        db.flush()
        return p.id


def _future(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _ready_post_op(phone: str, language: str | None = None) -> tuple[int, str, str]:
    """A patient whose surgery was actually done: pre-op history + completed plan + post-op episode."""
    pid = _patient(phone, language)
    assert client.post(f"/staff/patients/{pid}/stage", headers=H,
                       json={"to_stage": "pre_op"}).status_code == 200
    planned = (date.today() + timedelta(days=5)).isoformat()
    r = client.put(f"/staff/patients/{pid}/surgery-plan", headers=H,
                   json={"procedure_name": "Right knee replacement", "planned_date": planned,
                         "surgeon": "Dr P", "hospital": "City Hospital"})
    assert r.status_code == 200, r.text
    actual = (date.today() - timedelta(days=2)).isoformat()
    r = client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                    json={"actual_date": actual, "updated_by": "Dr Test"})
    assert r.status_code == 200, r.text
    return pid, planned, actual


def _body(phone: str, pid: int, **extra) -> dict:
    return {
        "name": "Post Op Flow Test", "phone": phone, "patient_id": pid, "consent": True,
        "reminder_message": "Recovery check-in after your surgery",
        "appointment_at": _future(5), "scheduled_call_at": _future(4),
        "stage": "post_op", **extra,
    }


def _schedule(phone: str, pid: int, **extra) -> int:
    r = client.post("/appointments", headers=H, json=_body(phone, pid, **extra))
    assert r.status_code == 201 and r.json()["stage"] == "post_op", r.text
    return r.json()["id"]


def _make_due(appt_id: int):
    """Pretend the call time has arrived (the API only accepts future times)."""
    with get_session() as db:
        a = db.get(Appointment, appt_id)
        a.scheduled_call_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        a.status, a.attempts, a.next_attempt_at = "pending", 0, None


def _callbacks(phone: str):
    with get_session() as db:
        return [(c.issue, c.urgency, c.reason, c.status, c.call_id)
                for c in db.scalars(select(Callback).where(Callback.phone == phone).order_by(Callback.id))]


def _run(test):
    _cleanup()
    set_reply_language("en")
    try:
        test()
    finally:
        _cleanup()


# ───────────── the call brief ─────────────

def t_the_post_op_brief_carries_the_actual_surgery_date_and_the_patient_language():
    pid, planned, actual = _ready_post_op(PHONES[0], language="or")
    appt = _schedule(PHONES[0], pid)                                   # no language sent: patient's is used

    brief = svc.get_brief(appt)
    assert brief["stage"] == "post_op" and brief["patient_id"] == pid
    assert brief["surgery"]["procedure_name"] == "Right knee replacement"
    assert brief["surgery"]["actual_date"] == date.fromisoformat(actual)
    assert brief["surgery"]["planned_date"] == date.fromisoformat(planned)   # the planned date is kept
    assert brief["surgery"]["status"] == "completed"
    assert brief["language"] == "or"                                   # falls back to the patient

    row = [x for x in svc.list_appointments() if x["id"] == appt][0]
    assert row["stage"] == "post_op" and row["status"] == "pending" and row["outcome"] is None

    profile = client.get(f"/staff/patients/{pid}", headers=H).json()
    mine = [a for a in profile["appointments"] if a["id"] == appt]
    assert len(mine) == 1 and mine[0]["stage"] == "post_op"


def t_a_post_op_reminder_can_be_rescheduled_but_never_moved_to_another_stage():
    pid, _, _ = _ready_post_op(PHONES[0])
    appt = _schedule(PHONES[0], pid)
    new_appointment = datetime.now(timezone.utc) + timedelta(days=12)
    new_call = datetime.now(timezone.utc) + timedelta(days=11)

    edit = _body(PHONES[0], pid, appointment_at=new_appointment.isoformat(),
                 scheduled_call_at=new_call.isoformat(), reminder_message="New follow-up")
    r = client.put(f"/appointments/{appt}", headers=H, json=edit)      # no stage sent: stays post_op
    assert r.status_code == 200, r.text
    brief = svc.get_brief(appt)
    assert brief["stage"] == "post_op" and brief["reminder_message"] == "New follow-up"
    assert abs((brief["appointment_at"] - new_appointment).total_seconds()) < 2

    moved = _body(PHONES[0], pid, stage="opd")
    r = client.put(f"/appointments/{appt}", headers=H, json=moved)
    assert r.status_code == 409 and "cannot be changed" in r.json()["detail"]
    assert svc.get_brief(appt)["stage"] == "post_op"

    same = _body(PHONES[0], pid, stage="post_op")
    assert client.put(f"/appointments/{appt}", headers=H, json=same).status_code == 200


def t_post_op_reminder_cannot_be_reassigned_or_edited_after_plan_regresses():
    pid, _, _ = _ready_post_op(PHONES[0])
    other, _, _ = _ready_post_op(PHONES[1])
    appt = _schedule(PHONES[0], pid)
    for body in (_body(PHONES[1], other), _body(PHONES[1], None),
                 _body("+919999900099", None)):
        r = client.put(f"/appointments/{appt}", headers=H, json=body)
        assert r.status_code == 400, r.text
    with get_session() as db:
        a = db.get(Appointment, appt)
        assert a.patient_id == pid and a.phone == PHONES[0]
        db.get(SurgeryPlan, a.surgery_plan_id).status = "planned"
    r = client.put(f"/appointments/{appt}", headers=H, json=_body(PHONES[0], pid))
    assert r.status_code == 400 and "completed" in r.json()["detail"].lower(), r.text


# ───────────── the real outbound script writing to the database ─────────────

def _calling_post_op(phone: str, pid: int) -> int:
    appt = _schedule(phone, pid)
    _make_due(appt)
    assert svc.claim_one(appt)["id"] == appt                            # the call is now "calling"
    return appt


def _config(appt: int, phone: str) -> dict:
    return {"configurable": {"appt_id": appt, "thread_id": CALL, "caller_phone": phone}}


def _turn(state: dict, text: str, config: dict) -> dict:
    return {**state, **g.reminder_assistant({**state, "messages": [HumanMessage(text)]}, config)}


def _pass_identity(state: dict, config: dict) -> dict:
    """Name confirm -> age -> age confirm, the shared outbound age gate."""
    state = _turn(state, "yes", config)                                  # name confirmed
    assert state["reminder_stage"] == "age", state
    # DOB 1990-01-01 -> age today (January 1 birthday has always passed)
    state = _turn(state, str(date.today().year - 1990), config)
    assert state["reminder_stage"] == "age_confirm", state
    state = _turn(state, "yes", config)                                  # age read back, confirmed
    return state


def t_an_urgent_post_op_report_is_saved_and_becomes_an_urgent_clinic_task():
    pid, _, _ = _ready_post_op(PHONES[0])
    appt = _calling_post_op(PHONES[0], pid)
    config = _config(appt, PHONES[0])
    alerts: list[tuple[str, str]] = []
    real_notify = g.notify_doctor
    g.notify_doctor = lambda message, level="info": (alerts.append((message, level)) or True)
    try:
        state = {"messages": [HumanMessage("yes")]}
        state = _pass_identity(state, config)
        assert state["reminder_stage"] == "checkin" and "action" not in state

        state = _turn(state, "I have heavy bleeding", config)            # urgent English words, no model
        assert state["action"] == "hangup" and state["reminder_stage"] == "finished"
    finally:
        g.notify_doctor = real_notify

    with get_session() as db:
        a = db.get(Appointment, appt)
        assert a.status == "completed" and a.outcome == "needs_help"
        assert a.feeling_note == "Feeling: I have heavy bleeding | Note: I have heavy bleeding"

    rows = _callbacks(PHONES[0])
    assert len(rows) == 1
    issue, urgency, reason, status, call_id = rows[0]
    assert issue == "Post-op check-in: the patient reports: I have heavy bleeding"
    assert urgency == "urgent" and reason == "stage_question" and status == "pending" and call_id == CALL
    assert len(alerts) == 1 and alerts[0][1] == "urgent"
    assert "bleeding" not in alerts[0][0].lower()                        # no medical words in the alert

    profile = client.get(f"/staff/patients/{pid}", headers=H).json()
    assert len(profile["concerns"]) == 1 and profile["concerns"][0]["urgency"] == "urgent"
    assert profile["concerns"][0]["reason"] == "stage_question"

    done = client.post(f"/staff/callbacks/{profile['concerns'][0]['id']}/status", headers=H,
                       json={"status": "approved"})
    assert done.status_code == 200 and done.json()["status"] == "approved"
    assert client.get(f"/staff/patients/{pid}", headers=H).json()["concerns"][0]["status"] == "approved"


def t_a_routine_concern_keeps_the_report_and_the_patients_exact_words():
    pid, _, _ = _ready_post_op(PHONES[0])
    appt = _calling_post_op(PHONES[0], pid)
    config = _config(appt, PHONES[0])
    alerts: list[tuple[str, str]] = []
    real_notify, real_urgency = g.notify_doctor, postop._concern_urgency
    g.notify_doctor = lambda message, level="info": (alerts.append((message, level)) or True)
    postop._concern_urgency = lambda text, language, on_error="routine": "routine"
    try:
        state = {"messages": [HumanMessage("yes")]}
        state = _pass_identity(state, config)
        assert state["reminder_stage"] == "checkin"

        state = _turn(state, "I feel fine, mild pain when walking", config)
        assert state["reminder_stage"] == "concerns"
        assert state["reminder_condition"] == "I feel fine, mild pain when walking"

        state = _turn(state, "Yes", config)                              # plain yes, no model
        assert state["reminder_stage"] == "ask_concern"

        state = _turn(state, "My wound is red and a little painful", config)
        assert state["action"] == "hangup" and state["reminder_stage"] == "finished"
    finally:
        g.notify_doctor, postop._concern_urgency = real_notify, real_urgency

    with get_session() as db:
        a = db.get(Appointment, appt)
        assert a.status == "completed" and a.outcome == "needs_help"
        assert a.feeling_note == ("Feeling: I feel fine, mild pain when walking"
                                  " | Note: My wound is red and a little painful")

    rows = _callbacks(PHONES[0])
    assert len(rows) == 1
    issue, urgency, reason, status, call_id = rows[0]
    assert issue == "Post-op check-in: the patient reports: My wound is red and a little painful"
    assert urgency == "routine" and reason == "stage_question" and status == "pending" and call_id == CALL
    assert alerts == []                                                  # a routine concern does not alert


TESTS = [v for k, v in list(globals().items()) if k.startswith("t_")]

if __name__ == "__main__":
    for fn in TESTS:
        _run(fn)
        print("PASS", fn.__name__)
