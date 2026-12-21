"""
note_clinic_question (the clinic task for pre-op / post-op callers) against the TEST database.
Never run against production. Run: python tests/test_preop_inbound_db.py
Creates callbacks for the throw-away phone +919999900061 and removes them.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, select  # noqa: E402

from app.agent.intake import tools as tools_module  # noqa: E402
from app.database import get_session  # noqa: E402
from app.models.callback import Callback  # noqa: E402

PHONE = "+919999900061"
CALL = "preop-db-test-call"
CONFIG = {"configurable": {"thread_id": CALL, "caller_phone": PHONE}}
STATE = {"patient_name": "Pre Op Test"}
alerts: list[str] = []


def _cleanup():
    with get_session() as db:
        db.execute(delete(Callback).where(Callback.phone == PHONE))


def _rows():
    with get_session() as db:
        return [(c.issue, c.urgency, c.reason, c.name, c.status, c.call_id)
                for c in db.scalars(select(Callback).where(Callback.phone == PHONE).order_by(Callback.id))]


def _tool(question, urgency="routine", state=STATE):
    return tools_module.note_clinic_question.invoke(
        {"question": question, "urgency": urgency, "state": state}, config=CONFIG)


def _run(test):
    _cleanup()
    alerts.clear()
    tools_module.notify_doctor = lambda message, level="info": alerts.append((level, message)) or True
    try:
        test()
    finally:
        _cleanup()


def t_a_question_becomes_one_clinic_task_with_the_patients_name():
    assert _tool("Should I stop my blood pressure tablet before surgery?") == "Saved for the clinic team."
    assert _rows() == [("Should I stop my blood pressure tablet before surgery?", "routine", "stage_question",
                        "Pre Op Test", "pending", CALL)]
    assert alerts == []                                           # a routine question does not alert the doctor


def t_asking_the_same_thing_twice_makes_one_task_but_different_questions_make_two():
    _tool("Can I eat the night before?")
    _tool("Can I eat the night before?")
    assert len(_rows()) == 1
    _tool("Which documents should I bring?")
    assert len(_rows()) == 2


def t_an_urgent_concern_is_marked_urgent_and_alerts_the_doctor_without_the_words_or_the_full_number():
    _tool("I have a fever and chest pain since morning", urgency="urgent")
    assert _rows()[0][1] == "urgent"
    assert len(alerts) == 1 and alerts[0][0] == "urgent"
    message = alerts[0][1]
    assert "fever" not in message and "chest" not in message                 # no medical words in the alert text
    assert PHONE not in message and message.count(PHONE[-4:]) == 1           # only the last 4 digits


def t_an_empty_question_is_not_saved():
    assert _tool("   ").startswith("NOT saved")
    assert _rows() == []


def t_a_database_failure_is_never_reported_as_saved():
    real = tools_module.get_session

    def broken():
        raise RuntimeError("db down")

    tools_module.get_session = broken
    try:
        assert _tool("Can I eat?") == "The question could NOT be saved."
    finally:
        tools_module.get_session = real
    assert _rows() == [] and alerts == []


def t_a_caller_without_a_known_name_still_gets_a_task():
    assert _tool("What time should I arrive?", state={}) == "Saved for the clinic team."
    assert _rows()[0][3] is None


def t_a_very_long_question_is_cut_not_rejected():
    assert _tool("x" * 3000) == "Saved for the clinic team."
    assert len(_rows()[0][0]) == 1000


def t_a_question_the_approved_info_answers_makes_no_task():
    real = tools_module._answerable_from_approved_info
    tools_module._answerable_from_approved_info = lambda question, patient_id: True
    try:
        assert _tool("When is my surgery?", state={"patient_name": "X", "patient_id": 1}) == tools_module.ANSWERABLE
        assert _rows() == []
        # an urgent concern is ALWAYS saved, even if the model thinks it is answerable
        assert _tool("Heavy bleeding", urgency="urgent", state={"patient_id": 1}) == "Saved for the clinic team."
        assert len(_rows()) == 1 and alerts
    finally:
        tools_module._answerable_from_approved_info = real


def t_a_question_the_approved_info_does_not_answer_is_saved():
    real = tools_module._answerable_from_approved_info
    tools_module._answerable_from_approved_info = lambda question, patient_id: False
    try:
        assert _tool("Should I stop my medicine?", state={"patient_id": 1}) == "Saved for the clinic team."
    finally:
        tools_module._answerable_from_approved_info = real
    assert len(_rows()) == 1


def t_the_answerable_check_never_drops_a_question_when_unsure():
    assert tools_module._answerable_from_approved_info("anything", None) is False            # no patient known
    real_llm, real_ctx = tools_module.get_llm, tools_module.patient_context.build_patient_context
    try:
        def broken(*args, **kwargs):
            raise RuntimeError("llm down")

        tools_module.patient_context.build_patient_context = lambda pid, verified: {"instructions": [], "questions": []}
        tools_module.get_llm = broken
        assert tools_module._answerable_from_approved_info("Can I eat?", 1) is False          # LLM error -> save it
        tools_module.get_llm = real_llm
        tools_module.patient_context.build_patient_context = broken
        assert tools_module._answerable_from_approved_info("Can I eat?", 1) is False          # DB error -> save it
    finally:
        tools_module.get_llm, tools_module.patient_context.build_patient_context = real_llm, real_ctx


TESTS = [v for k, v in list(globals().items()) if k.startswith("t_")]

if __name__ == "__main__":
    for fn in TESTS:
        _run(fn)
        print("PASS", fn.__name__)
