"""
Stage-scoped instructions, Q&A and agent context. Needs the TEST database. Never run against production.
Run: python tests/test_stage_instructions_db.py
Creates throw-away patients (+9199999000[9x]) and removes everything it created.
"""

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, select  # noqa: E402

from app.database import get_session  # noqa: E402
from app.models.appointment import Appointment  # noqa: E402
from app.models.care_episode import CareEpisode  # noqa: E402
from app.models.instruction_question import InstructionQuestion  # noqa: E402
from app.models.patient import Patient  # noqa: E402
from app.models.patient_booking import PatientBooking, PatientBookingEvent  # noqa: E402
from app.models.patient_instruction import PatientInstruction  # noqa: E402
from app.models.surgery_plan import SurgeryPlan  # noqa: E402
from app.services.shared import instructions as ins  # noqa: E402
from app.services.shared import patient_context, stages, surgery_plans  # noqa: E402

PHONES = ["+919999900091", "+919999900092"]


def _cleanup():
    with get_session() as db:
        ids = list(db.scalars(select(Patient.id).where(Patient.phone_number.in_(PHONES))))
        if ids:
            db.execute(delete(Appointment).where(Appointment.patient_id.in_(ids)))
            booking_ids = list(db.scalars(select(PatientBooking.id).where(PatientBooking.patient_id.in_(ids))))
            if booking_ids:
                db.execute(delete(PatientBookingEvent).where(PatientBookingEvent.booking_id.in_(booking_ids)))
                db.execute(delete(PatientBooking).where(PatientBooking.id.in_(booking_ids)))
            db.execute(delete(InstructionQuestion).where(InstructionQuestion.patient_id.in_(ids)))
            db.execute(delete(PatientInstruction).where(PatientInstruction.patient_id.in_(ids)))
            db.execute(delete(SurgeryPlan).where(SurgeryPlan.patient_id.in_(ids)))
            db.execute(delete(CareEpisode).where(CareEpisode.patient_id.in_(ids)))
            db.execute(delete(Patient).where(Patient.id.in_(ids)))


def _patient(phone: str) -> int:
    with get_session() as db:
        p = Patient(full_name="Context Test", phone_number=phone, date_of_birth=date(1990, 1, 1))
        db.add(p)
        db.flush()
        return p.id


def _approved_instruction(pid, text, stage):
    row = ins.create_instruction(pid, text, None, stage, "Doc")
    ins.approve_instruction(row["id"], "Dr Test")
    return row["id"]


def _approved_question(pid, q, a, stage):
    row = ins.create_question(pid, q, a, None, None, "Doc", stage)
    ins.approve_question(row["id"], "Dr Test")
    return row["id"]


def _texts(rows):
    return sorted(r["text"] for r in rows)


def _seed(pid):
    for stage in ("opd", "pre_op", "post_op"):
        _approved_instruction(pid, f"approved {stage} instruction", stage)
        _approved_question(pid, f"{stage} question?", f"{stage} answer", stage)
    ins.create_instruction(pid, "DRAFT pre_op instruction", None, "pre_op", "Doc")      # never usable
    ins.create_question(pid, "DRAFT pre_op question?", "DRAFT answer", None, None, "Doc", "pre_op")


def _run(test):
    _cleanup()
    try:
        test()
    finally:
        _cleanup()


def t_the_agent_gets_only_approved_rows_of_the_requested_stage():
    pid = _patient(PHONES[0])
    _seed(pid)
    for stage in ("opd", "pre_op", "post_op"):
        assert _texts(ins.get_approved_instructions(pid, stage)) == [f"approved {stage} instruction"]
        questions = ins.get_approved_questions(pid, stage)
        assert [q["question"] for q in questions] == [f"{stage} question?"]
    # the default is still OPD, exactly like Stage 1
    assert _texts(ins.get_approved_instructions(pid)) == ["approved opd instruction"]
    assert [q["question"] for q in ins.get_approved_questions(pid)] == ["opd question?"]


def t_staff_lists_can_be_filtered_by_stage_and_nothing_is_hidden_without_a_filter():
    pid = _patient(PHONES[0])
    _seed(pid)
    assert len(ins.list_instructions(pid)) == 4 and len(ins.list_questions(pid)) == 4          # all history
    assert {i["stage"] for i in ins.list_instructions(pid, "pre_op")} == {"pre_op"}
    assert len(ins.list_instructions(pid, "pre_op")) == 2                                       # approved + draft
    assert {q["stage"] for q in ins.list_questions(pid, "post_op")} == {"post_op"}
    assert ins.list_instructions(pid, "opd")[0]["stage"] == "opd"


def t_an_unknown_stage_is_rejected():
    pid = _patient(PHONES[0])
    for bad in (lambda: ins.create_instruction(pid, "x", None, "icu", "Doc"),
                lambda: ins.create_question(pid, "q", "a", None, None, "Doc", "icu"),
                lambda: ins.list_instructions(pid, "icu"),
                lambda: ins.list_questions(pid, "icu")):
        try:
            bad()
            raise AssertionError("an unknown stage was accepted")
        except ValueError as error:
            assert "Unknown stage" in str(error)


def t_editing_keeps_the_stage_and_archives_only_its_own_version():
    pid = _patient(PHONES[0])
    q1 = _approved_question(pid, "Fasting?", "Follow the written checklist.", "pre_op")
    other = _approved_question(pid, "Fasting?", "OPD answer", "opd")
    draft = ins.update_question(q1, "Fasting?", "Follow the NEW checklist.", None, "Doc")
    assert draft["stage"] == "pre_op" and draft["version"] == 2 and draft["status"] == "draft"
    # until the doctor approves v2, the agent still says v1
    assert [q["answer"] for q in ins.get_approved_questions(pid, "pre_op")] == ["Follow the written checklist."]
    ins.approve_question(draft["id"], "Dr Test")
    assert [q["answer"] for q in ins.get_approved_questions(pid, "pre_op")] == ["Follow the NEW checklist."]
    assert [q["answer"] for q in ins.get_approved_questions(pid, "opd")] == ["OPD answer"]        # untouched
    statuses = {r["id"]: r["status"] for r in ins.list_questions(pid)}
    assert statuses[q1] == "archived" and statuses[other] == "approved"                           # history kept


def t_an_unverified_caller_gets_no_stage_data_at_all():
    pid = _patient(PHONES[0])
    _seed(pid)
    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    context = patient_context.build_opd_context(pid, verified=False)
    assert set(context) == {"patient_id", "name", "language", "verified"}, context
    assert patient_context.build_opd_context(99999999, verified=True) == {}


def t_the_context_follows_the_patients_current_stage():
    pid = _patient(PHONES[0])
    _seed(pid)
    now = datetime.now(timezone.utc)
    with get_session() as db:
        # The agent context reads staff-confirmed bookings, never reminder-call rows.
        db.add(PatientBooking(patient_id=pid, stage="opd", status="confirmed",
                              appointment_at=now + timedelta(days=3)))
        db.add(PatientBooking(patient_id=pid, stage="pre_op", status="confirmed",
                              appointment_at=now + timedelta(days=9)))

    context = patient_context.build_opd_context(pid, verified=True)                    # still OPD
    assert context["stage"] == "opd" and "surgery_plan" not in context
    assert _texts([{"text": i["text"]} for i in context["instructions"]]) == ["approved opd instruction"]
    assert [q["question"] for q in context["questions"]] == ["opd question?"]
    assert abs((context["appointment"]["appointment_at"] - (now + timedelta(days=3))).total_seconds()) < 5

    stages.move_patient_stage(pid, "pre_op", "Dr Test")
    assert patient_context.build_opd_context(pid, verified=True)["surgery_plan"] is None   # no plan yet
    surgery_plans.upsert_plan(pid, {"procedure_name": "Right knee surgery",
                                    "planned_date": date.today() + timedelta(days=10)}, "Dr Test")
    context = patient_context.build_opd_context(pid, verified=True)
    assert context["stage"] == "pre_op"
    assert [i["text"] for i in context["instructions"]] == ["approved pre_op instruction"]      # not OPD, not draft
    assert [q["question"] for q in context["questions"]] == ["pre_op question?"]
    assert context["surgery_plan"]["procedure_name"] == "Right knee surgery"
    assert context["appointment"]["stage"] == "pre_op"
    assert abs((context["appointment"]["appointment_at"] - (now + timedelta(days=9))).total_seconds()) < 5

    stages.move_patient_stage(pid, "post_op", "Dr Test")
    context = patient_context.build_opd_context(pid, verified=True)
    assert context["stage"] == "post_op"
    assert [i["text"] for i in context["instructions"]] == ["approved post_op instruction"]
    assert context["surgery_plan"]["status"] == "completed" and context["appointment"] is None

    assert len(ins.list_instructions(pid)) == 4 and len(ins.list_questions(pid)) == 4             # nothing was deleted


def t_another_patients_data_never_leaks():
    a, b = _patient(PHONES[0]), _patient(PHONES[1])
    _seed(a)
    stages.move_patient_stage(a, "pre_op", "Dr Test")
    context = patient_context.build_opd_context(b, verified=True)
    assert context["stage"] == "opd" and context["instructions"] == [] and context["questions"] == []
    assert ins.get_approved_instructions(b, "pre_op") == [] and ins.get_approved_questions(b, "pre_op") == []


TESTS = [v for k, v in list(globals().items()) if k.startswith("t_")]

if __name__ == "__main__":
    for fn in TESTS:
        _run(fn)
        print("PASS", fn.__name__)
