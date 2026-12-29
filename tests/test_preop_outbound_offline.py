"""
Pre-op outbound reminder script. Offline: no database, no phone, no LLM (the model calls are faked).
Run: python tests/test_preop_outbound_offline.py
"""

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import HumanMessage  # noqa: E402

from app.agent.reminders import graph as g  # noqa: E402
from app.agent.reminders import preop  # noqa: E402
from app.agent.shared.loader import set_reply_language  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
CONFIG = {"configurable": {"appt_id": 1, "thread_id": "t1", "caller_phone": "+910000000000"}}
saved, tasks = [], []
BRIEF = {
    "id": 1, "stage": "pre_op", "patient_id": 7, "name": "Ramesh Kumar", "phone": "+910000000000",
    "appointment_at": datetime(2035, 12, 17, 19, 0, tzinfo=IST),
    "surgery": {"procedure_name": "Right knee surgery", "planned_date": date(2035, 12, 20), "status": "planned"},
    "reminder_message": "Follow the preparation checklist provided by the clinic", "language": "en",
    "expected_age": 42,
}
NOTE = "The doctor has asked you to follow the preparation checklist provided by the clinic."
_REAL_YES_NO = preop._yes_no


def setup(brief=None, record_ok=True, identity="yes", note=NOTE, yes_no=None):
    set_reply_language("en")
    saved.clear(); tasks.clear()
    b = brief or BRIEF
    g.appointment_service.get_brief = lambda _id: b
    g.appointment_service.record_outcome = lambda i, outcome, feeling="", note="": (saved.append((outcome, note)) or record_ok)
    g.call_service.create_callback = lambda **kw: tasks.append(kw) or True
    g._interpret_identity = lambda text, name: identity
    g._instruction_sentence = lambda items, lang: note
    g._approved_instructions = lambda appointment: ["x"]
    preop._yes_no = yes_no or _REAL_YES_NO


def run(stage, text, **extra):
    state = {"messages": [HumanMessage(text)], "reminder_stage": stage, **extra}
    return g.reminder_assistant(state, CONFIG)


def spoken(r):
    return r["messages"][0].content


def outcomes():
    return [o for o, _ in saved]


def pass_identity(age="42"):
    r = run("verify", "Yes, speaking")
    assert r["reminder_stage"] == "age" and spoken(r) == "Thank you. Could you also tell me your age?"
    r = run("age", age, **{k: r[k] for k in ("verify_attempts", "identity_mismatches") if k in r})
    assert r["reminder_stage"] == "age_confirm" and spoken(r) == f"You are {int(age)} years old, correct?"
    return run("age_confirm", "Yes", **{
        k: r[k] for k in ("given_age", "given_name", "verify_attempts", "identity_mismatches") if k in r
    })


# ───────────── step 1: identity (name + age), then "have you received the instructions?" ─────────────

def test_after_identity_the_call_says_the_surgery_date_and_asks_about_the_instructions():
    setup()
    r = pass_identity()
    assert r["reminder_stage"] == "prep" and "action" not in r
    assert spoken(r) == ("Thank you. I am calling from Dr. Pushpak Samal's clinic about your upcoming surgery on "
                         "20 December. Have you received and reviewed the preparation instructions provided by the clinic?")
    assert "Ramesh" not in spoken(r) and "knee" not in spoken(r).lower() and not saved


def test_the_surgery_plan_date_is_spoken_not_the_reminder_time():
    setup()
    assert "20 December" in spoken(pass_identity()) and "17 December" not in spoken(pass_identity())
    setup(brief={**BRIEF, "surgery": None})                                       # no plan: falls back to the event date
    assert "17 December" in spoken(pass_identity())


def test_wrong_age_never_shows_surgery_details_and_two_mismatches_offer_a_callback():
    setup()
    r = run("verify", "yes")
    r = run("age", "10", **{k: r[k] for k in ("verify_attempts", "identity_mismatches") if k in r})
    r = run("age_confirm", "Yes", **{k: r[k] for k in ("given_age", "given_name", "identity_mismatches") if k in r})
    assert r["reminder_stage"] == "verify_name" and r["identity_mismatches"] == 1
    assert "surgery" not in spoken(r).lower() and "December" not in spoken(r)
    r = run("age_confirm", "Yes", given_age=10, identity_mismatches=1)
    assert r["action"] == "hangup" and outcomes() == ["wrong_person"]
    assert "call you back" in spoken(r) and "surgery" not in spoken(r).lower() and "December" not in spoken(r)


def test_missing_expected_age_ends_safely_without_surgery_details():
    setup(brief={k: v for k, v in BRIEF.items() if k != "expected_age"})
    r = run("verify", "yes")
    assert r["action"] == "hangup" and "surgery" not in spoken(r).lower() and "December" not in spoken(r)
    assert len(tasks) == 1 and "age" in tasks[0]["issue"].lower() and not saved


def test_wrong_person_hears_nothing_private_and_is_retried():
    setup(identity="no")
    r = run("verify", "No")
    assert r["action"] == "hangup" and saved == [("wrong_person", "")]
    assert "surgery" not in spoken(r).lower() and "December" not in spoken(r)


def test_unclear_identity_repeats_without_details_and_a_past_date_is_never_spoken():
    setup(identity="unclear")
    r = run("verify", "hmm")
    assert r["reminder_stage"] == "verify" and "December" not in spoken(r) and "surgery" not in spoken(r).lower()
    setup(brief={**BRIEF, "appointment_at": datetime.now(timezone.utc) - timedelta(days=1)})
    r = run("verify", "yes")
    assert r["action"] == "hangup" and "December" not in spoken(r)


# ───────────── step 2: received the instructions? ─────────────

def test_instructions_received_hears_the_approved_note_then_the_questions_question():
    setup()
    r = run("prep", "Yes")
    assert r["reminder_stage"] == "questions" and "action" not in r and not saved
    assert spoken(r) == f"{NOTE} Do you have any questions or need clarification from the clinic team?"


def test_without_an_approved_note_only_the_questions_question_is_asked():
    setup(note=None)
    assert spoken(run("prep", "Yes")) == "Do you have any questions or need clarification from the clinic team?"


def test_instructions_not_received_needs_help_and_the_clinic_is_told():
    setup()
    r = run("prep", "No")
    assert outcomes() == ["needs_help"] and len(tasks) == 1 and r["action"] == "hangup"
    assert "NOT received" in tasks[0]["issue"] and tasks[0]["name"] == "Ramesh Kumar"
    assert spoken(r) == "Okay, our team will contact you with the preparation instructions. Thank you, take care."


def test_unclear_answer_is_asked_again_once_then_a_person_follows_up_and_nothing_is_completed():
    setup(yes_no=lambda text, q: "unclear")
    r1 = run("prep", "krrr")
    assert spoken(r1) == "Sorry, I did not understand. Have you received the preparation instructions?"
    assert r1["reminder_stage"] == "prep" and r1["attend_tries"] == 1 and not saved and not tasks
    r2 = run("prep", "krrr", attend_tries=1)
    assert r2["action"] == "hangup" and not saved and len(tasks) == 1
    assert run("prep", "[[silence]]")["attend_tries"] == 1                     # silence counts as unclear


# ───────────── step 3: any questions? ─────────────

def test_no_questions_is_saved_as_confirmed_and_ends_politely():
    setup(yes_no=lambda text, q: "no")
    r = run("questions", "No, everything is clear")
    assert outcomes() == ["confirmed"] and not tasks and r["action"] == "hangup"
    assert spoken(r) == "Thank you. Please follow the instructions provided by your doctor. Take care!"


def test_a_question_is_asked_for_but_never_answered_by_the_agent():
    setup()
    r = run("questions", "Yes")
    assert spoken(r) == "Please tell me your question and I will pass it to the clinic team."
    assert r["reminder_stage"] == "ask_question" and not saved and not tasks
    r = run("ask_question", "Should I stop my regular blood pressure medicine before surgery?")
    assert outcomes() == ["needs_help"] and r["action"] == "hangup"
    assert tasks[0]["issue"] == "Pre-op reminder call: the patient asked: Should I stop my regular blood pressure medicine before surgery?"
    assert spoken(r) == "Thank you. The clinic team will get back to you. Take care."          # no medical words at all


def test_a_question_that_is_never_said_still_creates_a_task():
    setup()
    r1 = run("ask_question", "[[silence]]")
    assert r1["reminder_stage"] == "ask_question" and r1["attend_tries"] == 1 and not tasks
    r2 = run("ask_question", "[[silence]]", attend_tries=1)
    assert r2["action"] == "hangup" and len(tasks) == 1 and not saved


def test_unclear_about_questions_is_asked_again_then_a_person_follows_up():
    setup(yes_no=lambda text, q: "unclear")
    r1 = run("questions", "hmm")
    assert spoken(r1) == "Sorry, I did not understand. Do you have any questions for the clinic team?"
    r2 = run("questions", "hmm", attend_tries=1)
    assert r2["action"] == "hangup" and not saved and len(tasks) == 1


def test_a_failed_save_is_never_reported_as_success():
    setup(record_ok=False, yes_no=lambda text, q: "no")
    r = run("questions", "No")
    assert "could not save" in spoken(r).lower() and r["action"] == "hangup" and not tasks


# ───────────── plain words, dispatch, languages ─────────────

def test_plain_yes_and_no_words_need_no_model():
    setup()
    preop._yes_no = _REAL_YES_NO
    real = preop.get_llm
    preop.get_llm = lambda: (_ for _ in ()).throw(AssertionError("the model must not be called"))
    try:
        assert preop._yes_no("Yes", "q") == "yes" and preop._yes_no("no.", "q") == "no"
        assert preop._yes_no("हाँ", "q") == "yes" and preop._yes_no("ନା", "q") == "no"
        assert preop._yes_no("okay", "q") == "unclear"          # ambiguous words go to the model; a model error -> unclear
    finally:
        preop.get_llm = real


def test_pre_op_and_opd_reminders_use_different_scripts():
    setup()
    assert "surgery" in spoken(pass_identity()) and "Will you be able to come?" not in spoken(pass_identity())
    setup(brief={**BRIEF, "stage": "opd", "surgery": None})
    opd = spoken(pass_identity())
    assert "Will you be able to come?" in opd and "surgery" not in opd
    setup(brief={k: v for k, v in BRIEF.items() if k not in ("stage", "surgery")})        # a Stage 1 brief has no stage
    assert "Will you be able to come?" in spoken(pass_identity())


def test_hindi_and_odia_lines_have_every_key_and_the_date_placeholder():
    for lang in ("hi", "or"):
        lines = preop.PREOP_LINES[lang]
        assert set(lines) == set(preop.PREOP_LINES["en"])
        lines["intro_prep"].format(date="20")
        assert "{date}" in lines["intro_prep"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
