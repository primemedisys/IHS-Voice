"""
Stage staff APIs, called over HTTP (FastAPI TestClient) against the TEST database. Never run against production.
Run: python tests/test_stage_api_db.py
Creates throw-away patients (+9199999000[7x]) and removes everything it created.
"""

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import get_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models.care_episode import CareEpisode  # noqa: E402
from app.models.instruction_question import InstructionQuestion  # noqa: E402
from app.models.patient import Patient  # noqa: E402
from app.models.patient_instruction import PatientInstruction  # noqa: E402
from app.models.surgery_plan import SurgeryPlan  # noqa: E402

if not settings.ADMIN_API_KEY:
    settings.ADMIN_API_KEY = "test-key"
H = {"X-API-Key": settings.ADMIN_API_KEY}
PHONES = ["+919999900071", "+919999900072"]
client = TestClient(app)


def _cleanup():
    with get_session() as db:
        ids = list(db.scalars(select(Patient.id).where(Patient.phone_number.in_(PHONES))))
        if ids:
            db.execute(delete(InstructionQuestion).where(InstructionQuestion.patient_id.in_(ids)))
            db.execute(delete(PatientInstruction).where(PatientInstruction.patient_id.in_(ids)))
            db.execute(delete(SurgeryPlan).where(SurgeryPlan.patient_id.in_(ids)))
            db.execute(delete(CareEpisode).where(CareEpisode.patient_id.in_(ids)))
            db.execute(delete(Patient).where(Patient.id.in_(ids)))


def _patient(phone: str) -> int:
    with get_session() as db:
        p = Patient(full_name="Api Stage Test", phone_number=phone, date_of_birth=date(1990, 1, 1))
        db.add(p)
        db.flush()
        return p.id


def _run(test):
    _cleanup()
    try:
        test()
    finally:
        _cleanup()


def t_every_route_needs_the_admin_key():
    pid = _patient(PHONES[0])
    for method, url in (("get", "/staff/patients"), ("get", f"/staff/patients/{pid}"),
                        ("post", f"/staff/patients/{pid}/stage"), ("get", f"/staff/patients/{pid}/surgery-plan"),
                        ("put", f"/staff/patients/{pid}/surgery-plan")):
        assert getattr(client, method)(url).status_code == 401, url
        assert getattr(client, method)(url, headers={"X-API-Key": "wrong"}).status_code == 401, url


def t_moving_a_patient_and_filtering_the_list_by_stage():
    pid = _patient(PHONES[0])
    other = _patient(PHONES[1])
    rows = client.get("/staff/patients?q=Api Stage Test", headers=H).json()
    assert {r["id"]: r["stage"] for r in rows} == {pid: "opd", other: "opd"}

    r = client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "pre_op", "updated_by": "Dr Test"})
    assert r.status_code == 200 and r.json()["from_stage"] == "opd" and r.json()["to_stage"] == "pre_op", r.text

    def ids(stage):
        return {x["id"] for x in client.get(f"/staff/patients?stage={stage}&q=Api Stage Test", headers=H).json()}

    assert ids("pre_op") == {pid} and ids("opd") == {other} and ids("post_op") == set()
    assert client.get("/staff/patients?stage=icu", headers=H).status_code == 400


def t_refused_moves_return_clear_errors_and_change_nothing():
    pid = _patient(PHONES[0])
    r = client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "post_op"})
    assert r.status_code == 409 and "OPD to POST-OP" in r.json()["detail"], r.text
    assert client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "icu"}).status_code == 422
    assert client.post(f"/staff/patients/99999999/stage", headers=H, json={"to_stage": "pre_op"}).status_code == 404
    client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "pre_op"})
    again = client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "pre_op"})
    assert again.status_code == 409 and "already" in again.json()["detail"]
    no_plan = client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "post_op"})
    assert no_plan.status_code == 409 and "surgery plan" in no_plan.json()["detail"]
    assert client.get(f"/staff/patients/{pid}", headers=H).json()["stage"] == "pre_op"


def t_surgery_plan_api():
    pid = _patient(PHONES[0])
    url = f"/staff/patients/{pid}/surgery-plan"
    got = client.get(url, headers=H).json()
    assert got == {"stage": "opd", "plan": None}
    r = client.put(url, headers=H, json={"procedure_name": "Right knee surgery"})
    assert r.status_code == 409 and "pre-op" in r.json()["detail"]                    # an OPD patient has no plan

    client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "pre_op"})
    assert client.put(url, headers=H, json={"planned_date": "2030-01-01"}).status_code == 400      # name required
    assert client.put(url, headers=H, json={"procedure_name": "Knee", "status": "maybe"}).status_code == 422
    assert client.put(url, headers=H, json={"procedure_name": "Knee", "planned_date": "not-a-date"}).status_code == 422
    assert client.get(url, headers=H).json()["plan"] is None                           # nothing half-saved

    day = (date.today() + timedelta(days=10)).isoformat()
    r = client.put(url, headers=H, json={"procedure_name": "Right knee surgery", "planned_date": day,
                                         "surgeon": "Dr P", "updated_by": "Dr Test"})
    assert r.status_code == 200 and r.json()["plan"]["planned_date"] == day and r.json()["plan"]["status"] == "planned"
    r = client.put(url, headers=H, json={"hospital": "City Hospital"})                  # partial update
    plan = r.json()["plan"]
    assert plan["hospital"] == "City Hospital" and plan["surgeon"] == "Dr P" and plan["planned_date"] == day
    assert client.get(url, headers=H).json()["stage"] == "pre_op"
    assert client.get("/staff/patients/99999999/surgery-plan", headers=H).status_code == 404
    assert client.put("/staff/patients/99999999/surgery-plan", headers=H, json={"procedure_name": "x"}).status_code == 404


def t_profile_shows_stage_episode_plan_and_only_one_stages_instructions():
    pid = _patient(PHONES[0])
    opd = client.post(f"/staff/patients/{pid}/instructions", headers=H, json={"instruction_text": "OPD: bring old X-rays"})
    assert opd.status_code == 201 and opd.json()["stage"] == "opd"                       # default = current stage

    client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "pre_op"})
    pre = client.post(f"/staff/patients/{pid}/instructions", headers=H, json={"instruction_text": "PRE-OP: follow checklist"})
    assert pre.json()["stage"] == "pre_op"                                               # now the default is pre_op
    explicit = client.post(f"/staff/patients/{pid}/instructions", headers=H,
                           json={"instruction_text": "OPD: second", "stage": "opd"})
    assert explicit.json()["stage"] == "opd"
    q = client.post(f"/staff/patients/{pid}/questions", headers=H, json={"question": "Fasting?", "answer": "Follow checklist"})
    assert q.json()["stage"] == "pre_op"
    assert client.post(f"/staff/patients/{pid}/instructions", headers=H,
                       json={"instruction_text": "x", "stage": "icu"}).status_code == 422

    profile = client.get(f"/staff/patients/{pid}", headers=H).json()                     # current stage = pre_op
    assert profile["stage"] == "pre_op" and profile["view_stage"] == "pre_op"
    assert [i["instruction_text"] for i in profile["instructions"]] == ["PRE-OP: follow checklist"]
    assert [x["question"] for x in profile["questions"]] == ["Fasting?"]
    assert profile["episode"]["stage"] == "pre_op" and len(profile["episodes"]) == 1 and profile["surgery_plan"] is None

    opd_view = client.get(f"/staff/patients/{pid}?stage=opd", headers=H).json()         # the OPD view has NO pre-op data
    assert profile["stage"] == "pre_op" and opd_view["view_stage"] == "opd"
    assert {i["instruction_text"] for i in opd_view["instructions"]} == {"OPD: bring old X-rays", "OPD: second"}
    assert opd_view["questions"] == []
    assert client.get(f"/staff/patients/{pid}?stage=icu", headers=H).status_code == 400
    assert client.get("/staff/patients/99999999", headers=H).status_code == 404


def t_full_journey_over_http_keeps_history():
    pid = _patient(PHONES[0])
    day = (date.today() - timedelta(days=1)).isoformat()
    client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "pre_op"})
    client.put(f"/staff/patients/{pid}/surgery-plan", headers=H, json={"procedure_name": "Knee surgery", "planned_date": day})
    r = client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "post_op"})
    assert r.status_code == 200 and r.json()["to_stage"] == "post_op"
    profile = client.get(f"/staff/patients/{pid}", headers=H).json()
    assert profile["stage"] == "post_op" and [e["stage"] for e in profile["episodes"]] == ["post_op", "pre_op"]
    assert profile["surgery_plan"]["status"] == "completed" and profile["surgery_plan"]["actual_date"] == day
    assert client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "pre_op"}).status_code == 409
    assert client.post(f"/staff/patients/{pid}/stage", headers=H, json={"to_stage": "opd"}).status_code == 409


def t_stage_one_patient_routes_still_work():
    pid = _patient(PHONES[0])
    r = client.patch(f"/staff/patients/{pid}", headers=H, json={"notes": "hello", "updated_by": "Dr Test"})
    assert r.status_code == 200 and r.json()["notes"] == "hello"
    ins = client.post(f"/staff/patients/{pid}/instructions", headers=H, json={"instruction_text": "Arrive early", "user": "Doc"})
    assert client.post(f"/staff/instructions/{ins.json()['id']}/approve", headers=H, json={"approved_by": "Dr Test"}).status_code == 200


TESTS = [v for k, v in list(globals().items()) if k.startswith("t_")]

if __name__ == "__main__":
    for fn in TESTS:
        _run(fn)
        print("PASS", fn.__name__)
