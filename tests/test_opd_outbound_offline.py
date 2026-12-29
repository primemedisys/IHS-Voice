"""Offline checks for the OPD reminder flow. Run: python tests/test_opd_outbound_offline.py"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import HumanMessage  # noqa: E402

from app.agent.reminders import graph as g  # noqa: E402
from app.agent.shared.loader import set_reply_language  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
CONFIG = {"configurable": {"appt_id": 1, "thread_id": "t1", "caller_phone": "+910000000000"}}

saved, callbacks = [], []
BRIEF = {
    "id": 1, "patient_id": 7, "name": "Ramesh Kumar", "phone": "+910000000000",
    "appointment_at": datetime(2035, 12, 10, 11, 0, tzinfo=IST),
    "injury_details": "Right knee injury", "reminder_message": "Bring previous X-ray reports",
    "language": "en", "expected_age": 42,
}
NOTE = "The doctor has asked you to bring your previous X-ray reports and arrive a little early for your consultation."

_REAL_ATTENDANCE = g._interpret_attendance
_REAL_YES_NO = g._interpret_yes_no
_REAL_AGE = g._interpret_age
_REAL_CONFIRM = g._interpret_confirmation
_REAL_FULL_NAME = g._interpret_full_name


def setup(brief=None, record_ok=True, identity="yes", note=NOTE):
    set_reply_language("en")
    g._interpret_attendance = _REAL_ATTENDANCE
    g._interpret_yes_no = _REAL_YES_NO
    g._interpret_age = _REAL_AGE
    g._interpret_confirmation = _REAL_CONFIRM
    g._interpret_full_name = _REAL_FULL_NAME
    saved.clear(); callbacks.clear()
    b = brief or BRIEF
    g.appointment_service.get_brief = lambda _id: b
    g.appointment_service.record_outcome = lambda i, outcome, feeling="", note="": (saved.append((outcome, note)) or record_ok)
    g.call_service.create_callback = lambda **kw: callbacks.append(kw) or True
    g._interpret_identity = lambda text, name: identity
    g._instruction_sentence = lambda items, lang: note


def run(stage, text, **extra):
    state = {"messages": [HumanMessage(text)], "reminder_stage": stage, **extra}
    return g.reminder_assistant(state, CONFIG)


def spoken(result):
    return result["messages"][0].content


def outcomes():
    return [o for o, _ in saved]


def pass_identity(age="42", name_reply="Yes, speaking"):
    """Walk the full outbound check: name yes -> age -> age read-back yes."""
    r = run("verify", name_reply)
    assert r["reminder_stage"] == "age" and "action" not in r
    r = run("age", age, **{k: r[k] for k in ("verify_attempts", "identity_mismatches") if k in r})
    assert r["reminder_stage"] == "age_confirm" and "action" not in r
    assert spoken(r) == f"You are {int(age)} years old, correct?"
    return run("age_confirm", "Yes", **{
        k: r[k] for k in ("given_age", "given_name", "verify_attempts", "identity_mismatches") if k in r
    })


ATTEND_LINE = ("Thank you. I am calling from Dr. Pushpak Samal's clinic about your "
               "upcoming appointment on 10 December at 11:00 AM. Will you be able to come?")


# ───────────── step 1: identity (name + age), then "Can you come?" ─────────────

def test_after_name_confirm_the_bot_asks_age_without_sharing_details():
    setup()
    r = run("verify", "Yes, speaking")
    assert r["reminder_stage"] == "age" and "action" not in r
    assert spoken(r) == "Thank you. Could you also tell me your age?"
    assert "December" not in spoken(r) and "X-ray" not in spoken(r) and not saved


def test_age_is_read_back_once_then_the_appointment_line_has_no_name_and_asks_will_you_be_able_to_come():
    setup()
    r = run("age", "42", verify_attempts=0)
    assert r["reminder_stage"] == "age_confirm" and r["given_age"] == 42
    assert spoken(r) == "You are 42 years old, correct?" and not saved
    assert "December" not in spoken(r) and "X-ray" not in spoken(r)
    r = run("age_confirm", "Yes", given_age=42)
    assert r["reminder_stage"] == "attend" and "action" not in r
    assert spoken(r) == ATTEND_LINE
    assert "Ramesh" not in spoken(r) and "X-ray" not in spoken(r) and "knee" not in spoken(r).lower()
    assert not saved


def test_age_within_one_year_passes_and_two_years_away_does_not():
    for age in ("41", "42", "43"):
        setup()
        assert spoken(pass_identity(age)) == ATTEND_LINE and not saved
    for age in ("40", "44"):
        setup()
        r = pass_identity(age)
        assert r["reminder_stage"] == "verify_name" and r["identity_mismatches"] == 1
        assert "December" not in spoken(r) and "X-ray" not in spoken(r) and not saved and "action" not in r


def test_second_mismatch_ends_with_callback_offer_and_records_wrong_person():
    setup()
    r = run("age_confirm", "Yes", given_age=20, identity_mismatches=1)
    assert r["action"] == "hangup" and outcomes() == ["wrong_person"]
    assert "call you back" in spoken(r) and "December" not in spoken(r) and "X-ray" not in spoken(r)


def test_retry_after_mismatch_checks_name_and_age_again():
    setup()
    r = run("verify_name", "Ramesh Kumar", identity_mismatches=1)
    assert r["reminder_stage"] == "age" and r["given_name"] == "Ramesh Kumar"
    r = run("age", "42", given_name="Ramesh Kumar", identity_mismatches=1)
    r = run("age_confirm", "Yes", **{k: r[k] for k in ("given_age", "given_name", "identity_mismatches")})
    assert r["reminder_stage"] == "attend" and spoken(r) == ATTEND_LINE
    # wrong name (even with a matching age) is a second mismatch
    setup()
    r = run("verify_name", "Vikram Patel", identity_mismatches=1)
    r = run("age", "42", **{k: r[k] for k in ("given_name", "identity_mismatches")})
    r = run("age_confirm", "Yes", **{k: r[k] for k in ("given_age", "given_name", "identity_mismatches")})
    assert r["action"] == "hangup" and outcomes() == ["wrong_person"] and "December" not in spoken(r)


def test_missing_expected_age_never_discloses_details_and_tells_staff():
    setup(brief={k: v for k, v in BRIEF.items() if k not in ("expected_age", "patient_age")})
    r = run("verify", "yes")
    assert r["action"] == "hangup" and not saved and len(callbacks) == 1
    assert "December" not in spoken(r) and "X-ray" not in spoken(r)
    assert "age" in callbacks[0]["issue"].lower()


def test_unclear_age_is_asked_again_then_ends_safely_with_callback_offer():
    setup()
    g._interpret_age = lambda text: None
    r1 = run("age", "hmm")
    assert spoken(r1) == "Sorry, could you tell me your age in years?" and r1["verify_attempts"] == 1
    assert r1["reminder_stage"] == "age" and not saved and not callbacks
    r2 = run("age", "hmm", verify_attempts=1)
    assert r2["action"] == "hangup" and "call you back" in spoken(r2) and len(callbacks) == 1 and not saved


def test_age_no_lets_the_caller_correct_it_before_sharing_details():
    setup()
    r = run("age_confirm", "No, 43", given_age=30)
    assert r["reminder_stage"] == "age_confirm" and r["given_age"] == 43
    assert spoken(r) == "You are 43 years old, correct?" and not saved
    assert "December" not in spoken(r)


def test_wrong_person_hears_nothing_private_and_is_retried():
    setup(identity="no")
    r = run("verify", "No")
    assert r["action"] == "hangup" and saved == [("wrong_person", "")]
    assert "December" not in spoken(r) and "X-ray" not in spoken(r)


def test_unclear_identity_repeats_without_details():
    setup(identity="unclear")
    r = run("verify", "hmm")
    assert r["reminder_stage"] == "verify" and "December" not in spoken(r)


def test_past_appointment_is_not_spoken():
    past = {**BRIEF, "appointment_at": datetime.now(timezone.utc) - timedelta(days=1)}
    setup(brief=past)
    r = run("verify", "yes")
    assert r["action"] == "hangup" and "December" not in spoken(r)


# ───────────── step 2: yes -> Confirmed, then the clinic's note, then goodbye ─────────────

def test_yes_is_saved_as_confirmed_at_once_and_the_note_follows():
    setup()
    r = run("attend", "Yes, I will.")
    assert outcomes() == ["confirmed"] and not callbacks
    assert spoken(r) == NOTE and r["reminder_stage"] == "ack" and "action" not in r


def test_okay_after_the_note_says_thank_you_and_hangs_up():
    for answer in ("Okay.", "Understood", "Yes, I will."):
        setup()
        g._interpret_attendance = lambda text: "attend"
        r = run("ack", answer)
        assert spoken(r) == "Thank you for confirming. We look forward to seeing you. Take care!"
        assert r["action"] == "hangup" and not saved and not callbacks      # nothing saved twice


def test_silence_after_the_note_still_ends_politely():
    setup()
    r = run("ack", "[[silence]]")
    assert r["action"] == "hangup" and spoken(r) == "Thank you for confirming. We look forward to seeing you. Take care!"


def test_no_note_goes_straight_to_goodbye_after_yes():
    setup(note=None)
    r = run("attend", "Yes")
    assert outcomes() == ["confirmed"] and r["action"] == "hangup"
    assert spoken(r) == "Thank you for confirming. We look forward to seeing you. Take care!"


def test_save_failure_is_not_reported_as_success():
    setup(record_ok=False)
    r = run("attend", "Yes")
    assert "could not save" in spoken(r).lower() and r["action"] == "hangup" and not callbacks


# ───────────── no / busy: ask about rescheduling ─────────────

def test_no_asks_if_they_want_to_reschedule_and_saves_nothing_yet():
    setup()
    r = run("attend", "No, I am busy")
    assert spoken(r) == "Okay, understood. Do you want to reschedule it?"
    assert r["reminder_stage"] == "resched" and not saved and not callbacks and "action" not in r


def test_reschedule_yes_saves_reschedule_and_a_staff_task():
    setup()
    r = run("resched", "Yes")
    assert outcomes() == ["reschedule"] and len(callbacks) == 1 and r["action"] == "hangup"
    assert "reschedule" in callbacks[0]["issue"].lower()
    assert spoken(r) == "Okay, our team will call you to change the time. Thank you, take care."


def test_reschedule_no_saves_cancelled_and_a_staff_task():
    setup()
    r = run("resched", "No")
    assert outcomes() == ["cancelled"] and len(callbacks) == 1 and r["action"] == "hangup"
    assert spoken(r) == "Okay, understood. Thank you, take care."


def test_asking_for_another_time_at_the_first_question_is_a_reschedule():
    setup()
    g._interpret_attendance = lambda text: "reschedule"
    r = run("attend", "Can we change the time?")
    assert outcomes() == ["reschedule"] and len(callbacks) == 1 and r["action"] == "hangup"


def test_call_me_back_is_saved_with_a_staff_task():
    setup()
    g._interpret_attendance = lambda text: "callback"
    r = run("attend", "Please call me later")
    assert outcomes() == ["callback"] and len(callbacks) == 1 and r["action"] == "hangup"


def test_changing_mind_after_the_note_updates_the_outcome():
    setup()
    g._interpret_attendance = lambda text: "reschedule"
    r = run("ack", "Actually can we change the time")
    assert outcomes() == ["reschedule"] and len(callbacks) == 1 and r["action"] == "hangup"


# ───────────── noise / unclear ─────────────

def test_unclear_first_answer_is_asked_again_in_a_short_line():
    setup()
    g._interpret_attendance = lambda text: "unclear"
    r = run("attend", "krrr")
    assert spoken(r) == "Sorry, I did not understand. Will you be able to come?"
    assert r["reminder_stage"] == "attend" and r["attend_tries"] == 1 and "action" not in r and not saved


def test_unclear_twice_creates_a_staff_task_and_is_not_completed():
    setup()
    g._interpret_attendance = lambda text: "unclear"
    r = run("attend", "krrr", attend_tries=1)
    assert r["action"] == "hangup" and not saved and len(callbacks) == 1
    assert spoken(r) == "Okay, thank you. Our team will contact you. Take care."


def test_silence_counts_as_unclear():
    setup()
    r = run("attend", "[[silence]]")
    assert r["reminder_stage"] == "attend" and r["attend_tries"] == 1 and not saved


def test_unclear_reschedule_answer_is_asked_again_then_a_person_follows_up():
    setup()
    g._interpret_yes_no = lambda text: "unclear"
    r1 = run("resched", "hmm")
    assert spoken(r1) == "Sorry, I did not understand. Do you want to reschedule it?" and r1["attend_tries"] == 1
    r2 = run("resched", "hmm", attend_tries=1)
    assert r2["action"] == "hangup" and not saved and len(callbacks) == 1


def test_quick_words_need_no_llm():
    setup()
    g.get_llm = lambda: (_ for _ in ()).throw(AssertionError("LLM must not be called"))
    assert g._interpret_attendance("Yes") == "attend" and g._interpret_attendance("No") == "cannot_attend"
    assert g._interpret_yes_no("Okay") == "yes" and g._interpret_yes_no("No") == "no"
    assert g._interpret_age("42") == 42 and g._interpret_age("I am 41 years old") == 41
    assert g._interpret_age("No, 43") == 43 and g._interpret_age("75") == 75
    assert g._interpret_confirmation("yes", "q") == "yes" and g._interpret_confirmation("नहीं", "q") == "no"


def test_date_question_repeats_details_without_saving_a_decision():
    for question in ("What date did you say?", "କେବେ କହିଲେ date-ଟା?"):
        setup()
        result = run("attend", question)
        assert spoken(result) == "Your appointment is on 10 December at 11:00 AM. Will you be able to come?"
        assert result["reminder_stage"] == "attend" and not saved and not callbacks
        followup = run("attend", "Yes", attend_tries=result["attend_tries"])
        assert outcomes() == ["confirmed"] and followup["reminder_stage"] == "ack"


def test_repeat_does_not_override_an_explicit_reschedule_request():
    from unittest.mock import Mock, patch
    setup()
    llm = Mock()
    llm.with_structured_output.return_value.invoke.return_value = g.AttendanceResult(intent="reschedule")
    with patch.object(g, "get_llm", return_value=llm):
        result = run("attend", "What date can we change the appointment to?")
    assert result["action"] == "hangup" and outcomes() == ["reschedule"]


def test_hindi_and_odia_lines_have_every_key_and_placeholder():
    for lang in ("hi", "or"):
        lines = g._ATTEND_LINES[lang]
        assert set(lines) == set(g._ATTEND_LINES["en"])
        assert "{first_name}" not in lines["intro"] and "{first_name}" not in lines["goodbye_confirmed"]
        lines["intro"].format(date="1", time="2")
        lines["repeat_appointment"].format(date="1", time="2")
        lines["goodbye_confirmed"].format()
        common = g._OUTBOUND_LINES[lang]
        assert set(common) == set(g._OUTBOUND_LINES["en"])
        common["unclear"].format(name="x")
        common["wrong"].format(name="x")
        common["age_confirm"].format(age=42)
        lines["instruction"].format(text="x")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
