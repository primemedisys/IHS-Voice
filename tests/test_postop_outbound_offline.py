"""
Post-op outbound check-in script. Offline: no database, no phone, no LLM (the model calls are faked).
Run: python tests/test_postop_outbound_offline.py
"""

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import HumanMessage  # noqa: E402

from app.agent.reminders import graph as g  # noqa: E402
from app.agent.reminders import postop  # noqa: E402
from app.agent.shared.loader import set_reply_language  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
CONFIG = {"configurable": {"appt_id": 1, "thread_id": "t1", "caller_phone": "+910000000000"}}
saved, tasks, alerts = [], [], []
_REAL_YES_NO = postop._yes_no
_REAL_URGENCY = postop._concern_urgency
BRIEF = {
    "id": 1, "stage": "post_op", "patient_id": 7, "name": "Ramesh Kumar", "phone": "+910000000000",
    "appointment_at": datetime(2035, 12, 20, 19, 0, tzinfo=IST),
    "surgery": {"procedure_name": "Right knee surgery", "planned_date": date(2035, 12, 10),
                "actual_date": date(2035, 12, 12), "status": "completed"},
    "reminder_message": "Recovery check-in", "language": "en", "expected_age": 42,
}


def setup(brief=None, record_ok=True, identity="yes", urgency="routine", yes_no=None):
    set_reply_language("en")
    saved.clear(); tasks.clear(); alerts.clear()
    b = brief or BRIEF
    g.appointment_service.get_brief = lambda _id: b
    g.appointment_service.record_outcome = (
        lambda i, outcome, feeling="", note="": (saved.append((outcome, feeling, note)) or record_ok))
    g.call_service.create_callback = lambda **kw: (tasks.append(kw) or True)
    g.notify_doctor = lambda message, level="info": (alerts.append((message, level)) or True)
    g._interpret_identity = lambda text, name: identity
    g._instruction_sentence = lambda items, lang: None
    g._approved_instructions = lambda appointment: []
    postop._concern_urgency = lambda text, lang, on_error="routine": urgency
    postop._yes_no = yes_no or (lambda text, question: "no")


def run(stage, text, **extra):
    state = {"messages": [HumanMessage(text)], "reminder_stage": stage, **extra}
    return g.reminder_assistant(state, CONFIG)


def spoken(result):
    return result["messages"][0].content


def outcomes():
    return [o for o, _, _ in saved]


def pass_identity(age="42"):
    r = run("verify", "Yes, speaking")
    assert r["reminder_stage"] == "age" and spoken(r) == "Thank you. Could you also tell me your age?"
    r = run("age", age, **{k: r[k] for k in ("verify_attempts", "identity_mismatches") if k in r})
    assert r["reminder_stage"] == "age_confirm" and spoken(r) == f"You are {int(age)} years old, correct?"
    return run("age_confirm", "Yes", **{
        k: r[k] for k in ("given_age", "given_name", "verify_attempts", "identity_mismatches") if k in r
    })


# ───────────── step 1: identity (name + age), then the check-in and the follow-up ─────────────

def test_after_identity_the_call_checks_in_and_gives_the_follow_up():
    setup()
    r = pass_identity()
    assert r["reminder_stage"] == "checkin" and "action" not in r
    assert spoken(r) == ("Thank you. I am calling from Dr. Pushpak Samal's clinic to check in after your "
                         "surgery on 12 December. Your next follow-up is on 20 December at 7:00 PM. "
                         "How are you feeling now?")
    assert "Ramesh" not in spoken(r) and "knee" not in spoken(r).lower() and not saved


def test_the_actual_surgery_date_is_spoken_and_the_planned_date_is_the_fallback():
    setup()
    assert "12 December" in spoken(pass_identity())
    setup(brief={**BRIEF, "surgery": {"planned_date": date(2035, 12, 10), "status": "completed"}})
    assert "10 December" in spoken(pass_identity())
    setup(brief={**BRIEF, "surgery": None})
    assert "after your surgery." in spoken(pass_identity()) and "follow-up" in spoken(pass_identity())


def test_wrong_age_never_shows_health_details_and_two_mismatches_offer_a_callback():
    setup()
    r = run("age_confirm", "Yes", given_age=10, identity_mismatches=1)
    assert r["action"] == "hangup" and outcomes() == ["wrong_person"]
    assert "call you back" in spoken(r) and "surgery" not in spoken(r).lower() and "December" not in spoken(r)


def test_missing_expected_age_ends_safely_without_health_details():
    setup(brief={k: v for k, v in BRIEF.items() if k != "expected_age"})
    r = run("verify", "yes")
    assert r["action"] == "hangup" and "surgery" not in spoken(r).lower() and "December" not in spoken(r)
    assert tasks and "age" in tasks[0]["issue"].lower() and not saved


def test_wrong_person_hears_nothing_private_and_is_retried():
    setup(identity="no")
    r = run("verify", "No")
    assert r["action"] == "hangup" and outcomes() == ["wrong_person"]
    assert "surgery" not in spoken(r).lower() and "December" not in spoken(r)


def test_unclear_identity_repeats_without_details_and_a_past_visit_is_never_spoken():
    setup(identity="unclear")
    r = run("verify", "hmm")
    assert r["reminder_stage"] == "verify" and "December" not in spoken(r) and "surgery" not in spoken(r).lower()
    setup(brief={**BRIEF, "appointment_at": datetime.now(timezone.utc) - timedelta(days=1)})
    r = run("verify", "yes")
    assert r["action"] == "hangup" and "December" not in spoken(r)


# ───────────── step 2: how are you feeling? ─────────────

def test_a_normal_check_in_keeps_the_report_and_asks_about_concerns():
    setup()
    r = run("checkin", "I am feeling fine, a little pain")
    assert r["reminder_stage"] == "concerns" and r["attend_tries"] == 0
    assert r["reminder_condition"] == "I am feeling fine, a little pain"
    assert spoken(r) == "Do you have any concerns or questions for the clinic team?"
    assert not saved and not tasks and not alerts


def test_an_urgent_report_is_saved_as_an_urgent_task_and_alerts_the_doctor():
    setup(urgency="urgent")
    r = run("checkin", "I have chest pain and cannot breathe")
    assert r["action"] == "hangup" and outcomes() == ["needs_help"]
    assert len(tasks) == 1 and tasks[0]["urgency"] == "urgent" and tasks[0]["reason"] == "stage_question"
    assert "chest pain" in tasks[0]["issue"] and tasks[0]["name"] == "Ramesh Kumar"
    assert alerts and alerts[0][1] == "urgent"
    assert spoken(r) == "Thank you. The clinic team will get back to you. Take care."


def test_silence_on_the_check_in_is_asked_once_then_a_person_follows_up():
    setup()
    r1 = run("checkin", "[[silence]]")
    assert r1["reminder_stage"] == "checkin" and r1["attend_tries"] == 1 and not saved and not tasks
    assert spoken(r1) == "Sorry, I did not understand. How are you feeling after your surgery?"
    r2 = run("checkin", "[[silence]]", attend_tries=1)
    assert r2["action"] == "hangup" and not saved and len(tasks) == 1


# ───────────── step 3: any concerns? ─────────────

def test_no_concerns_is_saved_as_confirmed_with_the_check_in_report():
    setup(yes_no=lambda text, q: "no")
    r = run("concerns", "No, everything is clear", reminder_condition="I am fine")
    assert outcomes() == ["confirmed"]
    assert saved[0] == ("confirmed", "I am fine", "No, everything is clear")
    assert not tasks and r["action"] == "hangup"
    assert spoken(r) == ("Thank you for the update. Please follow the recovery instructions given by "
                         "your doctor. Take care.")


def test_a_concern_is_asked_for_and_the_agents_exact_words_go_to_the_clinic():
    setup(yes_no=lambda text, q: "yes")
    r = run("concerns", "Yes", reminder_condition="I am fine")
    assert r["reminder_stage"] == "ask_concern"
    assert spoken(r) == "Please tell me your concern and I will pass it to the clinic team."

    r = run("ask_concern", "My wound is red and a little painful", reminder_condition="I am fine")
    assert outcomes() == ["needs_help"] and r["action"] == "hangup"
    assert saved[0] == ("needs_help", "I am fine", "My wound is red and a little painful")
    assert tasks[0]["urgency"] == "routine" and tasks[0]["reason"] == "stage_question"
    assert "My wound is red and a little painful" in tasks[0]["issue"]
    assert spoken(r) == "Thank you. The clinic team will get back to you. Take care."   # no medical words


def test_an_urgent_concern_is_marked_urgent_and_alerts_the_doctor():
    setup(urgency="urgent")
    r = run("ask_concern", "I have high fever and heavy bleeding", reminder_condition="ok")
    assert tasks[0]["urgency"] == "urgent" and alerts and alerts[0][1] == "urgent"
    assert r["action"] == "hangup" and outcomes() == ["needs_help"]


def test_unclear_about_concerns_is_asked_again_then_a_person_follows_up():
    setup(yes_no=lambda text, q: "unclear")
    r1 = run("concerns", "hmm", reminder_condition="fine")
    assert r1["reminder_stage"] == "concerns" and r1["attend_tries"] == 1 and not saved and not tasks
    assert spoken(r1) == "Sorry, I did not understand. Do you have any concerns or questions for the clinic team?"
    r2 = run("concerns", "hmm", reminder_condition="fine", attend_tries=1)
    assert r2["action"] == "hangup" and not saved and len(tasks) == 1


def test_a_concern_that_is_never_said_still_creates_a_task():
    setup()
    r1 = run("ask_concern", "[[silence]]")
    assert r1["reminder_stage"] == "ask_concern" and r1["attend_tries"] == 1 and not tasks
    r2 = run("ask_concern", "[[silence]]", attend_tries=1)
    assert r2["action"] == "hangup" and len(tasks) == 1 and not saved


def test_a_failed_save_is_never_reported_as_success():
    setup(record_ok=False, yes_no=lambda text, q: "no")
    r = run("concerns", "No", reminder_condition="fine")
    assert "could not save" in spoken(r).lower() and r["action"] == "hangup" and not tasks


def test_failed_concern_tasks_never_complete_the_reminder_or_promise_followup():
    for stage, text, extra in (
        ("checkin", "heavy bleeding", {}),
        ("ask_concern", "my wound is red", {"reminder_condition": "uncomfortable"}),
        ("checkin", "[[silence]]", {"attend_tries": 1}),
        ("concerns", "[[silence]]", {"attend_tries": 1}),
        ("ask_concern", "[[silence]]", {"attend_tries": 1}),
    ):
        setup(urgency="urgent")
        g.call_service.create_callback = lambda **kw: False
        result = run(stage, text, **extra)
        assert result["action"] == "hangup" and "could not save" in spoken(result).lower()
        assert not saved and not alerts


def test_a_callback_exception_also_reports_failure():
    setup()
    def fail(**kw):
        raise RuntimeError("callback unavailable")
    g.call_service.create_callback = fail
    result = run("ask_concern", "my wound is red")
    assert "could not save" in spoken(result).lower() and not saved


def test_a_saved_concern_survives_when_the_outcome_save_fails():
    setup(record_ok=False, urgency="urgent")
    result = run("ask_concern", "heavy bleeding")
    assert "could not save" in spoken(result).lower()
    assert len(tasks) == 1 and alerts


# ───────────── plain words, dispatch, languages ─────────────

def test_plain_yes_and_no_words_need_no_model():
    from app.agent.reminders import preop
    postop._yes_no = _REAL_YES_NO
    real = preop.get_llm
    preop.get_llm = lambda: (_ for _ in ()).throw(AssertionError("the model must not be called"))
    try:
        assert postop._yes_no("Yes", "q") == "yes" and postop._yes_no("no.", "q") == "no"
        assert postop._yes_no("हाँ", "q") == "yes" and postop._yes_no("ନା", "q") == "no"
    finally:
        preop.get_llm = real


def test_english_urgent_words_need_no_model():
    postop._concern_urgency = _REAL_URGENCY
    real = postop.get_llm
    postop.get_llm = lambda: (_ for _ in ()).throw(AssertionError("the model must not be called"))
    try:
        assert postop._concern_urgency("I have heavy bleeding", "en") == "urgent"
        assert postop._concern_urgency("fever after surgery", "en") == "urgent"
    finally:
        postop.get_llm = real


def test_post_op_pre_op_and_opd_reminders_use_different_scripts():
    setup()
    assert "check in after your surgery" in spoken(pass_identity())
    setup(brief={**BRIEF, "stage": "pre_op"})
    assert "preparation instructions" in spoken(pass_identity()).lower()
    setup(brief={**BRIEF, "stage": "opd", "surgery": None})
    assert "Will you be able to come?" in spoken(pass_identity())


def test_hindi_and_odia_lines_have_every_key_and_the_placeholders():
    for lang in ("hi", "or"):
        lines = postop.POSTOP_LINES[lang]
        assert set(lines) == set(postop.POSTOP_LINES["en"])
        lines["intro_checkin"].format(date="12", followup_date="20", followup_time="7")
        lines["intro_checkin_nodate"].format(followup_date="20", followup_time="7")
        assert "{date}" in lines["intro_checkin"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
