"""
Stage services against the TEST database (Docker Postgres). Never run against production.
Run: python tests/test_stage_services_db.py
Creates throw-away patients (phones +9199999000xx) and removes everything it created.
"""

import sys
import threading
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app.database import get_session  # noqa: E402
from app.models.care_episode import CareEpisode  # noqa: E402
from app.models.patient import Patient  # noqa: E402
from app.models.surgery_plan import SurgeryPlan  # noqa: E402
from app.services.shared import care_episodes, stages, surgery_plans  # noqa: E402
from app.services.shared.stages import StageError  # noqa: E402

PHONES = ["+919999900081", "+919999900082", "+919999900083"]


def _cleanup():
    with get_session() as db:
        ids = list(db.scalars(select(Patient.id).where(Patient.phone_number.in_(PHONES))))
        if ids:
            db.execute(delete(SurgeryPlan).where(SurgeryPlan.patient_id.in_(ids)))
            db.execute(delete(CareEpisode).where(CareEpisode.patient_id.in_(ids)))
            db.execute(delete(Patient).where(Patient.id.in_(ids)))


def _patient(phone: str) -> int:
    with get_session() as db:
        patient = Patient(full_name="Stage Test", phone_number=phone, date_of_birth=date(1990, 1, 1))
        db.add(patient)
        db.flush()
        return patient.id


def _raises(code: str, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except StageError as error:
        assert error.code == code, f"expected {code}, got {error.code}: {error}"
        return error
    raise AssertionError(f"expected StageError({code})")


def _run(test):
    _cleanup()
    try:
        test()
    finally:
        _cleanup()


def t_new_patient_is_opd_and_consistent():
    pid = _patient(PHONES[0])
    assert stages.resolve_patient_stage(pid) == "opd"
    assert stages.check_consistency(pid) == []
    assert care_episodes.get_active_episode(pid) is None and surgery_plans.get_plan(pid) is None
    _raises("not_found", stages.resolve_patient_stage, 99999999)


def t_opd_to_pre_op_opens_one_episode_and_cannot_repeat():
    pid = _patient(PHONES[0])
    result = stages.move_patient_stage(pid, "pre_op", "Dr Test")
    assert result["from_stage"] == "opd" and result["to_stage"] == "pre_op" and result["episode_id"]
    assert stages.resolve_patient_stage(pid) == "pre_op"
    episode = care_episodes.get_active_episode(pid)
    assert episode["stage"] == "pre_op" and episode["status"] == "active" and episode["created_by"] == "Dr Test"
    assert stages.check_consistency(pid) == []
    _raises("already_there", stages.move_patient_stage, pid, "pre_op", "Dr Test")


def t_forbidden_moves_are_rejected_and_change_nothing():
    pid = _patient(PHONES[0])
    _raises("not_allowed", stages.move_patient_stage, pid, "post_op", "Dr Test")     # cannot skip pre-op
    _raises("invalid_stage", stages.move_patient_stage, pid, "icu", "Dr Test")
    _raises("not_found", stages.move_patient_stage, 99999999, "pre_op", "Dr Test")
    assert stages.resolve_patient_stage(pid) == "opd" and care_episodes.list_episodes(pid) == []


def t_surgery_plan_needs_an_episode_and_is_validated():
    pid = _patient(PHONES[0])
    _raises("no_episode", surgery_plans.upsert_plan, pid, {"procedure_name": "Knee surgery"}, "Dr Test")
    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    _raises("invalid", surgery_plans.upsert_plan, pid, {"planned_date": date.today()}, "Dr Test")   # procedure missing
    _raises("invalid", surgery_plans.upsert_plan, pid, {"procedure_name": "  "}, "Dr Test")
    _raises("invalid", surgery_plans.upsert_plan, pid, {"procedure_name": "x" * 201}, "Dr Test")
    _raises("invalid", surgery_plans.upsert_plan, pid, {"procedure_name": "Knee", "status": "maybe"}, "Dr Test")
    _raises("invalid", surgery_plans.upsert_plan, pid, {"procedure_name": "Knee", "planned_date": "2026-12-20"}, "Dr Test")
    assert surgery_plans.get_plan(pid) is None                        # nothing half-saved

    plan = surgery_plans.upsert_plan(pid, {"procedure_name": "Right knee surgery", "surgeon": "Dr P"}, "Dr Test")
    assert plan["procedure_name"] == "Right knee surgery" and plan["status"] == "planned" and plan["planned_date"] is None
    day = date.today() + timedelta(days=14)
    plan = surgery_plans.upsert_plan(pid, {"planned_date": day}, "Dr Test")                         # partial update
    assert plan["planned_date"] == day.isoformat() and plan["surgeon"] == "Dr P"
    _raises("invalid", surgery_plans.upsert_plan, pid, {"procedure_name": ""}, "Dr Test")            # cannot blank it
    with get_session() as db:
        assert len(list(db.scalars(select(SurgeryPlan).where(SurgeryPlan.patient_id == pid)))) == 1  # still one plan


def t_post_op_needs_a_plan_with_a_date():
    pid = _patient(PHONES[0])
    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    _raises("plan_required", stages.move_patient_stage, pid, "post_op", "Dr Test")                   # no plan at all
    surgery_plans.upsert_plan(pid, {"procedure_name": "Knee surgery"}, "Dr Test")
    _raises("plan_required", stages.move_patient_stage, pid, "post_op", "Dr Test")                   # plan but no date
    surgery_plans.upsert_plan(pid, {"planned_date": date.today(), "status": "cancelled"}, "Dr Test")
    _raises("plan_cancelled", stages.move_patient_stage, pid, "post_op", "Dr Test")                  # cancelled plan
    assert stages.resolve_patient_stage(pid) == "pre_op"


def t_pre_op_to_post_op_keeps_all_history():
    pid = _patient(PHONES[0])
    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    day = date.today() - timedelta(days=1)
    surgery_plans.upsert_plan(pid, {"procedure_name": "Right knee surgery", "planned_date": day,
                                    "surgeon": "Dr P", "hospital": "City Hospital"}, "Dr Test")
    result = stages.move_patient_stage(pid, "post_op", "Dr Test")
    assert result["from_stage"] == "pre_op" and result["to_stage"] == "post_op"
    assert stages.resolve_patient_stage(pid) == "post_op" and stages.check_consistency(pid) == []

    history = care_episodes.list_episodes(pid)
    assert [e["stage"] for e in history] == ["post_op", "pre_op"]                    # nothing deleted
    assert [e["status"] for e in history] == ["active", "completed"]
    assert history[1]["ended_at"] is not None and history[0]["ended_at"] is None

    plan = surgery_plans.get_plan(pid)                                               # the post-op episode's plan
    assert plan["care_episode_id"] == history[0]["id"] and plan["status"] == "completed"
    assert plan["actual_date"] == day.isoformat() and plan["procedure_name"] == "Right knee surgery"
    assert plan["surgeon"] == "Dr P" and plan["hospital"] == "City Hospital"
    with get_session() as db:                                                        # the pre-op plan is still there
        old = db.scalar(select(SurgeryPlan).where(SurgeryPlan.care_episode_id == history[1]["id"]))
        assert old is not None and old.status == "completed"
        assert db.scalar(select(Patient.care_stage).where(Patient.id == pid)) == "post_op"
    for target in ("opd", "pre_op"):
        _raises("not_allowed", stages.move_patient_stage, pid, target, "Dr Test")    # post-op is the end


def t_cancelled_surgery_returns_to_opd_and_can_restart():
    pid = _patient(PHONES[0])
    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    surgery_plans.upsert_plan(pid, {"procedure_name": "Knee surgery", "planned_date": date.today()}, "Dr Test")
    stages.move_patient_stage(pid, "opd", "Dr Test")
    assert stages.resolve_patient_stage(pid) == "opd" and stages.check_consistency(pid) == []
    history = care_episodes.list_episodes(pid)
    assert len(history) == 1 and history[0]["status"] == "cancelled" and history[0]["ended_at"]
    assert surgery_plans.get_plan(pid) is None                                       # no active episode -> no active plan
    with get_session() as db:
        assert db.scalar(select(SurgeryPlan.status).where(SurgeryPlan.patient_id == pid)) == "cancelled"
    stages.move_patient_stage(pid, "pre_op", "Dr Test")                              # a new journey can start
    assert len(care_episodes.list_episodes(pid)) == 2
    assert surgery_plans.get_plan(pid) is None                                       # and it needs its own plan


def t_the_database_allows_only_one_active_episode_per_patient():
    pid = _patient(PHONES[0])
    with get_session() as db:
        db.add(CareEpisode(patient_id=pid, stage="pre_op", status="active"))
    try:
        with get_session() as db:
            db.add(CareEpisode(patient_id=pid, stage="pre_op", status="active"))
        raise AssertionError("a second active episode was accepted")
    except IntegrityError:
        pass
    with get_session() as db:                                                        # closed ones are unlimited
        db.add(CareEpisode(patient_id=pid, stage="pre_op", status="cancelled"))
        db.add(CareEpisode(patient_id=pid, stage="pre_op", status="completed"))
    assert len(care_episodes.list_episodes(pid)) == 3


def t_a_failed_move_leaves_the_old_state_untouched():
    pid = _patient(PHONES[0])
    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    surgery_plans.upsert_plan(pid, {"procedure_name": "Knee surgery", "planned_date": date.today()}, "Dr Test")
    before_history = care_episodes.list_episodes(pid)

    # Fail on the very last step of the move: every change (old episode closed, new episode opened, plan
    # copied, patient stage updated) is already made inside the transaction, but nothing is committed yet.
    real_logger = stages.logger

    class FailAtTheEnd:
        def info(self, *args, **kwargs):
            raise RuntimeError("failed after all changes, before the commit")

        warning = error = exception = info

    stages.logger = FailAtTheEnd()
    try:
        try:
            stages.move_patient_stage(pid, "post_op", "Dr Test")
            raise AssertionError("the failing move did not raise")
        except RuntimeError:
            pass
    finally:
        stages.logger = real_logger

    assert stages.resolve_patient_stage(pid) == "pre_op" and stages.check_consistency(pid) == []
    assert care_episodes.list_episodes(pid) == before_history                        # same episodes, same statuses
    assert surgery_plans.get_plan(pid)["status"] == "planned"                        # the old plan was not touched


def t_two_simultaneous_moves_make_exactly_one_episode():
    pid = _patient(PHONES[0])
    outcomes: list[str] = []

    def mover():
        try:
            stages.move_patient_stage(pid, "pre_op", "Dr Test")
            outcomes.append("moved")
        except StageError as error:
            outcomes.append(error.code)

    threads = [threading.Thread(target=mover) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["already_there", "moved"], outcomes
    assert len(care_episodes.list_episodes(pid)) == 1 and stages.check_consistency(pid) == []


def t_patients_are_independent():
    a, b = _patient(PHONES[0]), _patient(PHONES[1])
    stages.move_patient_stage(a, "pre_op", "Dr Test")
    assert stages.resolve_patient_stage(a) == "pre_op" and stages.resolve_patient_stage(b) == "opd"
    assert care_episodes.list_episodes(b) == [] and surgery_plans.get_plan(b) is None


def t_an_inconsistent_stage_is_detected():
    pid = _patient(PHONES[0])
    with get_session() as db:
        db.get(Patient, pid).care_stage = "pre_op"             # stage says pre_op but there is no episode
    problems = stages.check_consistency(pid)
    assert problems and "care_stage" in problems[0]


TESTS = [v for k, v in list(globals().items()) if k.startswith("t_")]

if __name__ == "__main__":
    for fn in TESTS:
        _run(fn)
        print("PASS", fn.__name__)
