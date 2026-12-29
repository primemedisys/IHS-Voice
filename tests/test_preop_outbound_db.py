"""
Pre-op reminder scheduling rules against the TEST database. Never run against production.
Run: python tests/test_preop_outbound_db.py
Creates throw-away patients (+9199999000[5x]) and removes everything it created.
No phone call is ever placed: only claim_due / claim_one (the database part of the scheduler) are called.
"""

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import get_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models.appointment import Appointment  # noqa: E402
from app.models.appointment_attempt import AppointmentAttempt  # noqa: E402
from app.models.care_episode import CareEpisode  # noqa: E402
from app.models.patient import Patient  # noqa: E402
from app.models.surgery_plan import SurgeryPlan  # noqa: E402
from app.services.outbound import appointments as svc  # noqa: E402
from app.services.shared import stages, surgery_plans  # noqa: E402

if not settings.ADMIN_API_KEY:
    settings.ADMIN_API_KEY = "test-key"
H = {"X-API-Key": settings.ADMIN_API_KEY}
PHONES = ["+919999900051", "+919999900052"]
client = TestClient(app)


def _cleanup():
    with get_session() as db:
        ids = list(db.scalars(select(Patient.id).where(Patient.phone_number.in_(PHONES))))
        appt_ids = list(db.scalars(select(Appointment.id).where(Appointment.phone.in_(PHONES))))
        if appt_ids:
            db.execute(delete(AppointmentAttempt).where(AppointmentAttempt.appointment_id.in_(appt_ids)))
            db.execute(delete(Appointment).where(Appointment.id.in_(appt_ids)))
        if ids:
            db.execute(delete(SurgeryPlan).where(SurgeryPlan.patient_id.in_(ids)))
            db.execute(delete(CareEpisode).where(CareEpisode.patient_id.in_(ids)))
            db.execute(delete(Patient).where(Patient.id.in_(ids)))


def _patient(phone: str, opted_out: bool = False) -> int:
    with get_session() as db:
        p = Patient(full_name="Preop Sched Test", phone_number=phone, date_of_birth=date(1990, 1, 1),
                    call_opted_out=opted_out)
        db.add(p)
        db.flush()
        return p.id


def _body(phone: str, **extra) -> dict:
    now = datetime.now(timezone.utc)
    body = {"name": "Preop Sched Test", "phone": phone, "consent": True, "reminder_message": "Follow the checklist",
            "appointment_at": (now + timedelta(days=10)).isoformat(),
            "scheduled_call_at": (now + timedelta(days=9)).isoformat()}
    if "patient_id" not in extra:
        # Like the dashboard: an existing patient is always linked explicitly by id.
        with get_session() as db:
            pid = db.scalar(select(Patient.id).where(Patient.phone_number == phone))
        if pid is not None:
            body["patient_id"] = pid
    return {**body, **extra}


def _ready_pre_op_patient(phone: str) -> int:
    pid = _patient(phone)
    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    surgery_plans.upsert_plan(pid, {"procedure_name": "Right knee surgery",
                                    "planned_date": date.today() + timedelta(days=12)}, "Dr Test")
    return pid


def _ready_post_op_patient(phone: str) -> int:
    """A patient whose surgery is done: active post-op episode with a completed surgery plan."""
    pid = _ready_pre_op_patient(phone)
    stages.move_patient_stage(pid, "post_op", "Dr Test")
    return pid


def _make_due(appt_id: int):
    """Pretend the call time has arrived (the API only accepts future times)."""
    with get_session() as db:
        a = db.get(Appointment, appt_id)
        a.scheduled_call_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        a.status, a.attempts, a.next_attempt_at = "pending", 0, None


def _run(test):
    _cleanup()
    try:
        test()
    finally:
        _cleanup()


def _claimed_ids():
    return [c["id"] for c in svc.claim_due(5)]


def t_a_pre_op_reminder_needs_a_linked_pre_op_patient_with_a_plan():
    r = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op"))
    assert r.status_code == 400 and "confirmed patient" in r.json()["detail"], r.text                    # nobody linked

    pid = _patient(PHONES[0])                                                                           # an OPD patient
    r = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op"))
    assert r.status_code == 400 and "not in pre-op" in r.json()["detail"], r.text

    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    r = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op"))
    assert r.status_code == 400 and "surgery plan" in r.json()["detail"], r.text

    surgery_plans.upsert_plan(pid, {"procedure_name": "Knee surgery", "planned_date": date.today() + timedelta(days=12)}, "Dr")
    r = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op"))
    assert r.status_code == 201 and r.json()["stage"] == "pre_op" and r.json()["patient_id"] == pid, r.text
    with get_session() as db:
        a = db.get(Appointment, r.json()["id"])
        episode = db.scalar(select(CareEpisode).where(CareEpisode.patient_id == pid, CareEpisode.status == "active"))
        plan = db.scalar(select(SurgeryPlan).where(SurgeryPlan.patient_id == pid))
        assert a.care_episode_id == episode.id and a.surgery_plan_id == plan.id


def t_a_cancelled_plan_blocks_new_pre_op_reminders_and_opted_out_patients_are_refused():
    pid = _ready_pre_op_patient(PHONES[0])
    surgery_plans.upsert_plan(pid, {"status": "cancelled"}, "Dr Test")
    assert client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op")).status_code == 400

    pid2 = _ready_pre_op_patient(PHONES[1])
    with get_session() as db:
        db.execute(Patient.__table__.update().where(Patient.phone_number == PHONES[1]).values(call_opted_out=True))
    r = client.post("/appointments", headers=H, json=_body(PHONES[1], stage="pre_op"))
    assert r.status_code == 400 and "consented" in r.json()["detail"], r.text
    r = client.post("/appointments", headers=H, json=_body(PHONES[1], stage="pre_op", patient_id=pid2))
    assert r.status_code == 400 and "consented" in r.json()["detail"], r.text


def t_the_stage_of_a_reminder_cannot_be_changed_but_its_other_fields_can():
    _ready_pre_op_patient(PHONES[0])
    appt = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op")).json()["id"]
    r = client.put(f"/appointments/{appt}", headers=H, json=_body(PHONES[0], stage="opd"))
    assert r.status_code == 409 and "cannot be changed" in r.json()["detail"]
    edit = _body(PHONES[0])                                                      # no stage sent: stays pre_op
    edit["reminder_message"] = "A new approved message"
    assert client.put(f"/appointments/{appt}", headers=H, json=edit).status_code == 200
    row = [x for x in client.get("/appointments", headers=H).json() if x["id"] == appt][0]
    assert row["stage"] == "pre_op" and row["reminder_message"] == "A new approved message"


def t_edit_cannot_change_a_linked_reminders_patient_or_phone():
    pid = _ready_pre_op_patient(PHONES[0])
    other = _ready_pre_op_patient(PHONES[1])
    for stage in ("opd", "pre_op"):
        r = client.post("/appointments", headers=H, json=_body(PHONES[0], stage=stage))
        assert r.status_code == 201, r.text
        appt = r.json()["id"]
        with get_session() as db:
            a = db.get(Appointment, appt)
            original = (a.patient_id, a.phone, a.care_episode_id, a.surgery_plan_id)
        for body in (_body(PHONES[1], patient_id=other), _body(PHONES[1]),
                     _body("+919999900099")):
            edit = client.put(f"/appointments/{appt}", headers=H, json=body)
            assert edit.status_code == 400, edit.text
        with get_session() as db:
            a = db.get(Appointment, appt)
            assert (a.patient_id, a.phone, a.care_episode_id, a.surgery_plan_id) == original
            assert a.patient_id == pid
        assert client.delete(f"/appointments/{appt}", headers=H).status_code == 200   # free the phone for the next stage


def t_edit_cannot_revive_a_pre_op_reminder_from_a_closed_episode():
    pid = _ready_pre_op_patient(PHONES[0])
    appt = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op")).json()["id"]
    stages.move_patient_stage(pid, "opd", "Dr Test")
    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    surgery_plans.upsert_plan(pid, {"procedure_name": "New surgery", "planned_date": date.today()}, "Dr Test")
    r = client.put(f"/appointments/{appt}", headers=H, json=_body(PHONES[0]))
    assert r.status_code == 400 and "different care episode" in r.json()["detail"], r.text


def t_the_scheduler_calls_a_due_pre_op_reminder_of_a_patient_still_in_pre_op():
    _ready_pre_op_patient(PHONES[0])
    appt = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op")).json()["id"]
    assert _claimed_ids() == []                                                  # the call time is in the future
    _make_due(appt)
    assert _claimed_ids() == [appt]
    with get_session() as db:                                                    # an attempt row was opened
        assert db.scalar(select(AppointmentAttempt.attempt_no).where(AppointmentAttempt.appointment_id == appt)) == 1
    assert _claimed_ids() == []                                                  # never claimed twice


def t_a_pre_op_reminder_is_not_called_after_the_patient_leaves_pre_op():
    pid = _ready_pre_op_patient(PHONES[0])
    appt = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op")).json()["id"]
    _make_due(appt)

    stages.move_patient_stage(pid, "opd", "Dr Test")                             # surgery cancelled
    assert _claimed_ids() == [] and svc.claim_one(appt) is None

    _make_due(appt)
    stages.move_patient_stage(pid, "pre_op", "Dr Test")                          # a new journey: a NEW pre-op episode is active
    assert _claimed_ids() == [] and svc.claim_one(appt) is None  # old episode must never be called again

    _make_due(appt)
    surgery_plans.upsert_plan(pid, {"procedure_name": "Knee", "planned_date": date.today()}, "Dr Test")
    stages.move_patient_stage(pid, "post_op", "Dr Test")                         # operated: pre-op calls stop
    assert _claimed_ids() == [] and svc.claim_one(appt) is None


def t_post_op_reminders_need_an_active_post_op_episode_and_a_completed_surgery():
    pid = _ready_pre_op_patient(PHONES[0])
    r = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="post_op"))
    assert r.status_code == 400 and "not in post-op" in r.json()["detail"], r.text

    stages.move_patient_stage(pid, "post_op", "Dr Test")                         # surgery done
    r = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="post_op"))
    assert r.status_code == 201 and r.json()["stage"] == "post_op", r.text
    appt = r.json()["id"]
    with get_session() as db:
        a = db.get(Appointment, appt)
        episode = db.scalar(select(CareEpisode).where(CareEpisode.patient_id == pid, CareEpisode.status == "active"))
        plan = db.scalar(select(SurgeryPlan).where(SurgeryPlan.care_episode_id == episode.id))
        assert a.care_episode_id == episode.id and a.surgery_plan_id == plan.id
        assert plan.status == "completed"                                        # completed surgery plan

    assert _claimed_ids() == []                                                  # the call time is in the future
    _make_due(appt)
    assert _claimed_ids() == [appt]                                              # scheduler calls it

    with get_session() as db:                                                    # reset so Call now can run
        a = db.get(Appointment, appt)
        a.status, a.attempts = "pending", 0
        db.execute(delete(AppointmentAttempt).where(AppointmentAttempt.appointment_id == appt))
    assert svc.claim_one(appt)["id"] == appt                                     # Call now works

    with get_session() as db:
        a = db.get(Appointment, appt)
        a.status, a.attempts = "pending", 0
        db.execute(delete(AppointmentAttempt).where(AppointmentAttempt.appointment_id == appt))
        db.scalar(select(CareEpisode).where(
            CareEpisode.patient_id == pid, CareEpisode.status == "active")).status = "completed"
    assert svc.claim_one(appt) is None                                           # episode closed: never called
    _make_due(appt)
    assert _claimed_ids() == []


def t_post_op_reminders_are_never_called_without_an_active_post_op_episode_and_opd_still_is():
    _patient(PHONES[0])
    now = datetime.now(timezone.utc)
    with get_session() as db:
        pid = db.scalar(select(Patient.id).where(Patient.phone_number == PHONES[0]))
        for days, stage in ((3, "opd"), (4, "post_op")):
            db.add(Appointment(patient_id=pid, patient_name="Preop Sched Test", phone=PHONES[0], stage=stage,
                               appointment_at=now + timedelta(days=days), scheduled_call_at=now - timedelta(minutes=5),
                               reminder_message="x", status="pending"))
    with get_session() as db:
        by_stage = {a.stage: a.id for a in db.scalars(select(Appointment).where(Appointment.phone == PHONES[0]))}
    assert svc.claim_one(by_stage["post_op"]) is None                            # no post-op episode yet
    claimed = _claimed_ids()
    assert claimed == [by_stage["opd"]], claimed                                 # only the OPD one


def t_an_opted_out_pre_op_patient_is_never_called():
    pid = _ready_pre_op_patient(PHONES[0])
    appt = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op")).json()["id"]
    _make_due(appt)
    with get_session() as db:
        db.get(Patient, pid).call_opted_out = True
    assert _claimed_ids() == [] and svc.claim_one(appt) is None


def t_the_call_brief_carries_the_stage_and_the_surgery_plan():
    _ready_pre_op_patient(PHONES[0])
    appt = client.post("/appointments", headers=H, json=_body(PHONES[0], stage="pre_op")).json()["id"]
    brief = svc.get_brief(appt)
    assert brief["stage"] == "pre_op" and brief["surgery"]["procedure_name"] == "Right knee surgery"
    assert brief["surgery"]["planned_date"] == date.today() + timedelta(days=12)
    assert [x for x in svc.list_appointments() if x["id"] == appt][0]["stage"] == "pre_op"


def t_old_opd_reminders_are_untouched():
    pid = _patient(PHONES[0])
    r = client.post("/appointments", headers=H, json=_body(PHONES[0]))
    assert r.status_code == 201 and r.json()["stage"] == "opd" and r.json()["patient_id"] == pid
    brief = svc.get_brief(r.json()["id"])
    assert brief["stage"] == "opd" and brief["surgery"] is None
    _make_due(r.json()["id"])
    assert _claimed_ids() == [r.json()["id"]]


TESTS = [v for k, v in list(globals().items()) if k.startswith("t_")]

if __name__ == "__main__":
    for fn in TESTS:
        _run(fn)
        print("PASS", fn.__name__)
