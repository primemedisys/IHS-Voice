"""
Post-op staff workflow over HTTP (FastAPI TestClient) against the TEST database.
Never run against production. Run: python tests/test_postop_staff_db.py
Creates throw-away patients (+9199999000[9x]), their reminders and callbacks, and removes them.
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
from app.models.callback import Callback  # noqa: E402
from app.models.care_episode import CareEpisode  # noqa: E402
from app.models.instruction_question import InstructionQuestion  # noqa: E402
from app.models.patient import Patient  # noqa: E402
from app.models.patient_instruction import PatientInstruction  # noqa: E402
from app.models.surgery_plan import SurgeryPlan  # noqa: E402

if not settings.ADMIN_API_KEY:
    settings.ADMIN_API_KEY = "test-key"
H = {"X-API-Key": settings.ADMIN_API_KEY}
PHONES = ["+919999900091", "+919999900092"]
CALL = "postop-staff-db-test"
client = TestClient(app)


def _cleanup():
    with get_session() as db:
        ids = list(db.scalars(select(Patient.id).where(Patient.phone_number.in_(PHONES))))
        db.execute(delete(Appointment).where(Appointment.phone.in_(PHONES)))
        db.execute(delete(Callback).where(Callback.phone.in_(PHONES)))
        if ids:
            db.execute(delete(InstructionQuestion).where(InstructionQuestion.patient_id.in_(ids)))
            db.execute(delete(PatientInstruction).where(PatientInstruction.patient_id.in_(ids)))
            db.execute(delete(SurgeryPlan).where(SurgeryPlan.patient_id.in_(ids)))
            db.execute(delete(CareEpisode).where(CareEpisode.patient_id.in_(ids)))
            db.execute(delete(Patient).where(Patient.id.in_(ids)))


def _patient(phone: str) -> int:
    with get_session() as db:
        p = Patient(full_name="Post Op Staff Test", phone_number=phone, date_of_birth=date(1990, 1, 1))
        db.add(p)
        db.flush()
        return p.id


def _future(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _in_pre_op(pid: int, planned_in: int = 10) -> str:
    assert client.post(f"/staff/patients/{pid}/stage", headers=H,
                       json={"to_stage": "pre_op"}).status_code == 200
    planned = (date.today() + timedelta(days=planned_in)).isoformat()
    r = client.put(f"/staff/patients/{pid}/surgery-plan", headers=H,
                   json={"procedure_name": "Right knee surgery", "planned_date": planned,
                         "surgeon": "Dr P", "hospital": "City Hospital"})
    assert r.status_code == 200, r.text
    return planned


def _run(test):
    _cleanup()
    try:
        test()
    finally:
        _cleanup()


def t_surgery_completion_records_the_real_date_and_keeps_history():
    pid = _patient(PHONES[0])
    planned = _in_pre_op(pid, planned_in=10)
    actual = (date.today() - timedelta(days=1)).isoformat()

    r = client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                    json={"actual_date": actual, "updated_by": "Dr Test"})
    assert r.status_code == 200 and r.json()["to_stage"] == "post_op", r.text
    assert r.json()["surgery_plan"]["status"] == "completed"
    assert r.json()["surgery_plan"]["actual_date"] == actual
    assert r.json()["surgery_plan"]["planned_date"] == planned          # the planned date is kept

    profile = client.get(f"/staff/patients/{pid}", headers=H).json()
    assert profile["stage"] == "post_op" and profile["surgery_plan"]["status"] == "completed"
    assert profile["surgery_plan"]["actual_date"] == actual
    assert [e["stage"] for e in profile["episodes"]] == ["post_op", "pre_op"]
    assert [e["status"] for e in profile["episodes"]] == ["active", "completed"]

    again = client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                        json={"actual_date": actual})
    assert again.status_code == 409                                  # post-op is the end


def t_surgery_completion_is_validated_and_changes_nothing_on_error():
    pid = _patient(PHONES[0])
    actual = date.today().isoformat()

    assert client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                       json={"actual_date": actual}).status_code == 409      # cannot skip pre-op
    assert client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                       json={}).status_code == 422                            # actual_date is required

    client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "pre_op"})
    no_plan = client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                          json={"actual_date": actual})
    assert no_plan.status_code == 409 and "surgery plan" in no_plan.json()["detail"]

    planned = (date.today() + timedelta(days=7)).isoformat()
    client.put(f"/staff/patients/{pid}/surgery-plan", headers=H,
               json={"procedure_name": "Knee surgery", "planned_date": planned})
    future = client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                         json={"actual_date": (date.today() + timedelta(days=1)).isoformat()})
    assert future.status_code == 400 and "past or present" in future.json()["detail"].lower()

    profile = client.get(f"/staff/patients/{pid}", headers=H).json()
    assert profile["stage"] == "pre_op" and profile["surgery_plan"]["status"] == "planned"
    assert profile["surgery_plan"]["actual_date"] is None


def t_post_op_followup_reminder_needs_completed_surgery():
    pid = _patient(PHONES[0])
    _in_pre_op(pid, planned_in=10)
    body = {
        "name": "Post Op Staff Test", "phone": PHONES[0], "patient_id": pid,
        "appointment_at": _future(5), "scheduled_call_at": _future(4),
        "reminder_message": "Follow-up after surgery", "consent": True, "stage": "post_op",
    }
    before = client.post("/appointments", headers=H, json=body)
    assert before.status_code == 400 and "post-op" in before.json()["detail"].lower()

    actual = (date.today() - timedelta(days=1)).isoformat()
    assert client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                       json={"actual_date": actual}).status_code == 200
    after = client.post("/appointments", headers=H, json=body)
    assert after.status_code == 201 and after.json()["stage"] == "post_op", after.text
    assert after.json()["patient_id"] == pid

    profile = client.get(f"/staff/patients/{pid}", headers=H).json()
    assert any(a["stage"] == "post_op" and a["id"] == after.json()["id"]
               for a in profile["appointments"])


def t_recovery_instructions_and_questions_are_stage_scoped():
    pid = _patient(PHONES[0])
    client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "pre_op"})
    assert client.post(f"/staff/patients/{pid}/instructions", headers=H,
                       json={"instruction_text": "PRE-OP: follow the checklist"}).status_code == 201

    actual = (date.today() - timedelta(days=1)).isoformat()
    planned = (date.today() + timedelta(days=10)).isoformat()
    client.put(f"/staff/patients/{pid}/surgery-plan", headers=H,
               json={"procedure_name": "Knee surgery", "planned_date": planned})
    assert client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                       json={"actual_date": actual}).status_code == 200

    post = client.post(f"/staff/patients/{pid}/instructions", headers=H,
                       json={"instruction_text": "RECOVERY: keep the wound dry"})
    assert post.status_code == 201 and post.json()["stage"] == "post_op"      # default = current stage
    q = client.post(f"/staff/patients/{pid}/questions", headers=H,
                    json={"question": "When can I walk?", "answer": "Follow the physiotherapy plan."})
    assert q.status_code == 201 and q.json()["stage"] == "post_op"

    current = client.get(f"/staff/patients/{pid}", headers=H).json()
    assert current["stage"] == "post_op" and current["view_stage"] == "post_op"
    assert [i["instruction_text"] for i in current["instructions"]] == ["RECOVERY: keep the wound dry"]
    assert [x["question"] for x in current["questions"]] == ["When can I walk?"]

    pre = client.get(f"/staff/patients/{pid}?stage=pre_op", headers=H).json()
    assert [i["instruction_text"] for i in pre["instructions"]] == ["PRE-OP: follow the checklist"]
    assert pre["questions"] == []

    opd = client.get(f"/staff/patients/{pid}?stage=opd", headers=H).json()
    assert opd["instructions"] == [] and opd["questions"] == []


def t_post_op_concerns_are_visible_on_the_profile_and_the_callbacks_list():
    pid = _patient(PHONES[0])
    other = _patient(PHONES[1])
    _in_pre_op(pid, planned_in=10)
    assert client.post(f"/staff/patients/{pid}/surgery-completed", headers=H,
                       json={"actual_date": (date.today() - timedelta(days=2)).isoformat()}).status_code == 200

    with get_session() as db:
        db.add(Callback(call_id=CALL, phone=PHONES[0], name="Post Op Staff Test",
                        issue="My wound is red and a little painful", urgency="urgent",
                        reason="stage_question", status="pending",
                        created_at=datetime.now(timezone.utc)))

    profile = client.get(f"/staff/patients/{pid}", headers=H).json()
    assert len(profile["concerns"]) == 1
    concern = profile["concerns"][0]
    assert concern["issue"] == "My wound is red and a little painful"
    assert concern["urgency"] == "urgent" and concern["reason"] == "stage_question"
    assert concern["status"] == "pending" and concern["call_id"] == CALL

    assert client.get(f"/staff/patients/{other}", headers=H).json()["concerns"] == []

    rows = client.get("/staff/callbacks?status=pending", headers=H).json()
    mine = [r for r in rows if r["phone"] == PHONES[0]]
    assert len(mine) == 1 and mine[0]["reason"] == "stage_question"
    assert mine[0]["issue"] == "My wound is red and a little painful"

    done = client.post(f"/staff/callbacks/{mine[0]['id']}/status", headers=H, json={"status": "approved"})
    assert done.status_code == 200 and done.json()["status"] == "approved"


def t_every_new_route_needs_the_admin_key():
    pid = _patient(PHONES[0])
    for method, url, body in (
        ("post", f"/staff/patients/{pid}/surgery-completed", {"actual_date": date.today().isoformat()}),
    ):
        assert getattr(client, method)(url, json=body).status_code == 401
        assert getattr(client, method)(url, json=body, headers={"X-API-Key": "wrong"}).status_code == 401


TESTS = [v for k, v in list(globals().items()) if k.startswith("t_")]

if __name__ == "__main__":
    for fn in TESTS:
        _run(fn)
        print("PASS", fn.__name__)
