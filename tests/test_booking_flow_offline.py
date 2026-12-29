"""
Offline tests for the end-of-call flow (no LLM, no database, no phone).
Run:  python -m pytest tests/test_booking_flow_offline.py   (or: python tests/test_booking_flow_offline.py)
"""

import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import HumanMessage  # type: ignore

from app.agent.booking import nodes as bn
from app.agent.booking import extractors as ex
from app.agent.booking import flow
from app.agent.shared.loader import set_reply_language, validate_data_files

# Monday 23 Nov 2026, 11:00 IST
NOW = datetime(2026, 11, 23, 11, 0, tzinfo=flow.IST)
SAVED: list = []


def setup_module(_=None):
    validate_data_files()
    set_reply_language("en")
    ex._llm_choice = lambda text: "unclear"        # no LLM in tests
    ex._llm_slot = lambda text, today: None
    bn.answer_question = lambda state: "The clinic is at Bhubaneswar."
    bn._save_slot = lambda state, config, slot, text: SAVED.append((slot, text)) or True
    flow.now_ist = lambda: NOW
    # Tests must not depend on the hours currently set in data/clinic_info.json.
    flow.load_hours = lambda: flow.Hours(
        open_days=(0, 1, 2, 3, 4, 5), open_time=flow.time(10, 0), close_time=flow.time(18, 0)
    )


def turn(phase, text, **extra):
    state = {"phase": phase, "messages": [HumanMessage(text)], **extra}
    return bn.booking_flow(state, {"configurable": {"thread_id": "t", "caller_phone": "1"}})


def say(out):
    return out["messages"][0].content


# ---------- hours / validation ----------
def test_hours():
    assert flow.is_open_now(NOW)
    assert not flow.is_open_now(datetime(2026, 11, 22, 11, 0, tzinfo=flow.IST))     # Sunday
    assert not flow.is_open_now(datetime(2026, 11, 23, 18, 0, tzinfo=flow.IST))     # closing time
    assert flow.validate_slot(flow.Slot(day=date(2026, 11, 29)), NOW) == "closed_day"
    assert flow.validate_slot(flow.Slot(day=date(2026, 11, 24), hhmm="19:00"), NOW) == "outside_hours"
    assert flow.validate_slot(flow.Slot(day=date(2026, 11, 22)), NOW) == "past"
    assert flow.validate_slot(flow.Slot(day=date(2026, 11, 23), hhmm="10:30"), NOW) == "past"
    assert flow.validate_slot(flow.Slot(day=date(2026, 11, 24), hhmm="17:00"), NOW) is None


# ---------- choices ----------
def test_choices():
    c = ex.classify_choice
    assert c("yes please") == "transfer"
    assert c("haan connect karo") == "transfer"
    assert c("हाँ") == "transfer"
    assert c("ହଁ") == "transfer"
    assert c("call me later") == "callback"
    assert c("no I don't want to book") == "no_booking"
    assert c("नहीं") == "no_booking"
    assert c("what is your address?") == "question"
    assert c("hmm") == "unclear"
    assert c("") == "unclear"


def test_clear_booking_and_assistant_requests_transfer_when_offered():
    for text in (
        "ହଁ, ମୋତେ ଏବେ appointment book କରିବାର ଅଛି।",
        "ଆଜ୍ଞା ହଁ, ମୋତେ appointment book କରିବାର ଅଛି ଏବେ।",
        "yes, I want to book an appointment now",
        "yes I want an appointment",
        "हाँ मुझे अभी अपॉइंटमेंट बुक करना है",
        "I want to talk to the assistant now",
        "ହଁ ମୋତେ ଏବେ assistant ସହିତ କଥା ହେବାର ଅଛି",
    ):
        assert ex.classify_choice(text) == "transfer", text
        out = turn(flow.PHASE_OFFER, text)
        assert out["action"] == "receptionist" and out["phase"] == flow.PHASE_TRANSFERRING, text


def test_booking_desire_does_not_override_other_intents_or_closed_hours():
    from unittest.mock import patch
    for text in (
        "yes I want an appointment but I'm outside",
        "yes I want to book an appointment but call me later",
    ):
        assert ex.classify_choice(text) == "callback", text
        assert turn(flow.PHASE_OFFER, text).get("action") != "receptionist"
    for text in (
        "yes I want an appointment but what is the fee?",
        "yes I want an appointment but my pain is worse",
        "yes I want an appointment tomorrow at 5 pm",
        "I don't want an appointment",
        "don't connect me",
    ):
        assert ex.classify_choice(text) != "transfer", text
    with patch.object(flow, "is_open_now", return_value=False):
        out = turn(flow.PHASE_OFFER, "yes I want to book an appointment now")
    assert out["phase"] == flow.PHASE_SLOT and out.get("action") is None


def test_unavailable_now_requests_callback_not_transfer():
    for text in (
        "ମୁଁ ଏବେ ଟିକେ available ନାହିଁ",
        "ହଁ ମୁଁ ଏବେ ଟିକେ ବାହାରେ ଅଛି ଏବେ ତ କଥା ହେଇ ପାରିବିନି",
        "I'm not available now", "I'm outside", "I can't talk now",
        "I am busy", "अभी मैं बाहर हूँ",
    ):
        assert ex.classify_choice(text) == "callback", text
        out = turn(flow.PHASE_OFFER, text)
        assert out["phase"] == flow.PHASE_SLOT and out.get("action") is None, text
        assert "team should call you" in say(out), text


def test_callback_prompt_in_each_language():
    try:
        for lang in ("en", "hi", "or"):
            set_reply_language(lang)
            out = turn(flow.PHASE_OFFER, "I'm outside")
            assert out["slot_purpose"] == "callback"
            assert say(out) == bn._CALLBACK_ASK[lang]
    finally:
        set_reply_language("en")


def test_outside_acknowledgement_never_implies_transfer():
    for text in ("ହଁ ମୁଁ ତ ଏବେ just ଟିକେ ବାହାରିଥିଲି।", "yes I went outside"):
        assert ex.classify_choice(text) == "unclear"
        out = turn(flow.PHASE_OFFER, text)
        assert out.get("action") != "receptionist"


def test_acknowledgement_with_question_does_not_transfer():
    from unittest.mock import patch
    text = "yes, what is the clinic address?"
    assert ex.classify_choice(text) == "question"
    with patch.object(bn, "_respond_to_question", return_value="The clinic is in Bhubaneswar."):
        out = turn(flow.PHASE_OFFER, text)
    assert out.get("action") != "receptionist"
    assert "Bhubaneswar" in say(out)
    assert ex.classify_choice("yes I have another concern") == "unclear"
    assert ex.classify_choice("please") == "unclear"
    assert ex.classify_choice("don't connect me") == "unclear"
    assert ex.classify_choice("can you connect me?") == "transfer"


def test_appointment_request_is_not_dropped_when_unavailable():
    from unittest.mock import patch
    text = "I need an appointment tomorrow at 5 pm but I'm outside"
    with patch.object(bn, "_save_callback_slot", return_value=True) as callback_save, \
         patch.object(bn, "_save_slot", return_value=True) as appointment_save:
        out = turn(flow.PHASE_OFFER, text)
    assert out["slot_purpose"] == "appointment"
    assert out["phase"] == flow.PHASE_ANYTHING_ELSE
    appointment_save.assert_called_once()
    callback_save.assert_not_called()


def test_mixed_language_appointment_request_preserved():
    from unittest.mock import patch
    text = "ମତେ appointment ଦରକାର but ମୁଁ ଏବେ ବାହାରେ ଅଛି କାଲି evening 5:00 PM ପାଇଁ appointment ହେଇପାରିବ କି?"
    with patch.object(bn, "_save_callback_slot", return_value=True) as callback_save, \
         patch.object(bn, "_save_slot", return_value=True) as appointment_save:
        out = turn(flow.PHASE_OFFER, text)
    assert out["slot_purpose"] == "appointment"
    assert out["phase"] == flow.PHASE_ANYTHING_ELSE
    appointment_save.assert_called_once()
    callback_save.assert_not_called()


def test_appointment_and_callback_time_is_clarified():
    from unittest.mock import patch
    text = "I need an appointment but call me tomorrow at 5 pm"
    with patch.object(bn, "_save_callback_slot", return_value=True) as callback_save, \
         patch.object(bn, "_save_slot", return_value=True) as appointment_save:
        out = turn(flow.PHASE_OFFER, text)
    assert out["phase"] == flow.PHASE_SLOT_KIND
    appointment_save.assert_not_called()
    callback_save.assert_not_called()


def test_explicit_no_appointment_stays_no_booking():
    for text in (
        "I don't want an appointment",
        "I am not available now and I don't want to book",
        "ଆପଏଣ୍ଟମେଣ୍ଟ ଦରକାର ନାହିଁ",
    ):
        assert ex.classify_choice(text) == "no_booking", text
        out = turn(flow.PHASE_OFFER, text)
        assert out["phase"] == flow.PHASE_ANYTHING_ELSE and out.get("action") is None, text


def test_callback_time_is_not_saved_as_appointment_time():
    from unittest.mock import patch
    with patch.object(bn, "_save_callback_slot", return_value=True) as callback_save, \
         patch.object(bn, "_save_slot", return_value=True) as appointment_save:
        out = turn(flow.PHASE_SLOT, "tomorrow at 5 pm", slot_purpose="callback")
        assert out["phase"] == flow.PHASE_ANYTHING_ELSE and "callback time" in say(out)
        callback_save.assert_called_once()
        appointment_save.assert_not_called()


def test_ambiguous_callback_or_visit_time_is_clarified():
    from unittest.mock import patch
    with patch.object(bn, "_save_callback_slot", return_value=True) as callback_save, \
         patch.object(bn, "_save_slot", return_value=True) as appointment_save:
        out = turn(flow.PHASE_SLOT, "tomorrow at 5 pm available?", slot_purpose="callback")
        assert out["phase"] == flow.PHASE_SLOT_KIND
        assert "call you" in say(out) and "appointment" in say(out)
        callback_save.assert_not_called()
        appointment_save.assert_not_called()
        confirmed = turn(flow.PHASE_SLOT_KIND, "appointment", slot_purpose="callback",
                         slot_date=out["slot_date"], slot_time=out["slot_time"])
        assert confirmed["phase"] == flow.PHASE_ANYTHING_ELSE
        appointment_save.assert_called_once()
        callback_save.assert_not_called()


def test_invalid_ambiguous_time_is_not_saved_or_confirmed():
    from unittest.mock import patch
    with patch.object(bn, "_save_callback_slot", return_value=True) as callback_save, \
         patch.object(bn, "_save_slot", return_value=True) as appointment_save:
        out = turn(flow.PHASE_SLOT, "tomorrow at 7 pm available?", slot_purpose="callback")
        assert out.get("phase") != flow.PHASE_SLOT_KIND
        assert "10 AM to 6 PM" in say(out)
        callback_save.assert_not_called()
        appointment_save.assert_not_called()


def test_unclear_callback_or_visit_kind_is_never_silently_saved():
    from unittest.mock import patch
    with patch.object(bn, "_save_callback_slot", return_value=True) as callback_save, \
         patch.object(bn, "_save_slot", return_value=True) as appointment_save:
        out = turn(flow.PHASE_SLOT_KIND, "yes", slot_purpose="callback", slot_date="2026-11-24",
                   slot_time="17:00")
        assert out["phase"] == flow.PHASE_SLOT_KIND
        callback_save.assert_not_called()
        appointment_save.assert_not_called()


def test_is_no():
    assert ex.is_no("no thanks")
    assert ex.is_no("नहीं बस")
    assert ex.is_no("that's all")
    assert not ex.is_no("no but what are your timings?")
    assert not ex.is_no("no but my pain is worse")
    assert not ex.is_no("what is the fee")


# ---------- slot reading ----------
def test_slots():
    r = ex.extract_slot("tomorrow at 5 pm", NOW, use_llm=False)
    assert r.slot.day == date(2026, 11, 24) and r.slot.hhmm == "17:00"
    r = ex.extract_slot("tomorrow evening", NOW, use_llm=False)
    assert r.slot.day == date(2026, 11, 24) and r.slot.bucket == "evening" and r.slot.hhmm is None
    r = ex.extract_slot("kal 4 baje", NOW, use_llm=False)
    assert r.slot.day == date(2026, 11, 24) and r.slot.hhmm == "16:00"
    r = ex.extract_slot("शनिवार सुबह", NOW, use_llm=False)
    assert r.slot.day == date(2026, 11, 28) and r.slot.bucket == "morning"
    r = ex.extract_slot("any time is fine", NOW, use_llm=False)
    assert r.flexible
    r = ex.extract_slot("is tomorrow available?", NOW, use_llm=False)
    assert r.slot.day == date(2026, 11, 24) and r.asks_availability
    r = ex.extract_slot("sunday at 11", NOW, use_llm=False)
    assert r.slot.day == date(2026, 11, 29)
    r = ex.extract_slot("କାଲି 7 ବେଳକୁ", NOW, use_llm=False)
    assert r.slot.hhmm == "19:00"
    r = ex.extract_slot("କାଲି ସନ୍ଧ୍ୟା 5", NOW, use_llm=False)
    assert r.slot.hhmm == "17:00"
    r = ex.extract_slot("tomorrow 11 ବେଳେ", NOW, use_llm=False)
    assert r.slot.hhmm == "11:00"


# ---------- the whole ending ----------
def test_transfer_when_open():
    out = turn(flow.PHASE_OFFER, "yes connect me")
    assert out["action"] == "receptionist" and out["phase"] == flow.PHASE_TRANSFERRING


def test_transfer_when_closed():
    flow.now_ist = lambda: datetime(2026, 11, 22, 11, 0, tzinfo=flow.IST)     # Sunday
    try:
        out = turn(flow.PHASE_OFFER, "yes")
        assert out["phase"] == flow.PHASE_SLOT and out.get("action") is None
        assert "closed" in say(out)
    finally:
        flow.now_ist = lambda: NOW


def test_no_booking_then_goodbye():
    out = turn(flow.PHASE_OFFER, "no thanks")
    assert out["phase"] == flow.PHASE_ANYTHING_ELSE and "anything else" in say(out)
    out = turn(flow.PHASE_ANYTHING_ELSE, "no")
    assert out["action"] == "end" and out["phase"] == flow.PHASE_DONE and "Take care" in say(out)


def test_question_then_reask():
    out = turn(flow.PHASE_OFFER, "where is the clinic?")
    assert "Bhubaneswar" in say(out) and "book an appointment" in say(out)
    assert out.get("action") is None and "phase" not in out


def test_slot_happy_path():
    SAVED.clear()
    out = turn(flow.PHASE_SLOT, "tomorrow at 5 pm")
    assert out["phase"] == flow.PHASE_ANYTHING_ELSE and "5 PM" in say(out) and "Tuesday, 24 November" in say(out)
    assert SAVED and SAVED[0][1].startswith("Tuesday")


def test_failed_callback_save_does_not_promise_confirmation():
    from unittest.mock import patch
    with patch.object(bn, "_save_slot", return_value=False):
        out = turn(flow.PHASE_SLOT, "tomorrow at 5 pm")
        assert out["action"] == "end"
        assert "could not save" in say(out).lower()
        assert "will call" not in say(out).lower()


def test_clinical_question_is_saved_before_claiming_it():
    from unittest.mock import patch
    from app.agent.intake.tools import note_clinic_question
    question = "Will I need surgery for my leg?"
    with patch.object(note_clinic_question, "func", return_value="Saved for the clinic team.") as save:
        out = bn._respond_to_question({"messages": [HumanMessage(question)], "caller_type": "new"},
                                      {"configurable": {"thread_id": "t", "caller_phone": "1"}})
        assert save.called and "noted" in out.lower()
    with patch.object(note_clinic_question, "func", return_value="The question could NOT be saved."):
        out = bn._respond_to_question({"messages": [HumanMessage(question)]},
                                      {"configurable": {"thread_id": "t", "caller_phone": "1"}})
        assert "could not save" in out.lower() and "noted" not in out.lower()


def test_slot_day_then_time():
    out = turn(flow.PHASE_SLOT, "tomorrow")
    assert "what time" in say(out).lower() and out["slot_date"] == "2026-11-24"
    out2 = turn(flow.PHASE_SLOT, "evening", slot_date=out["slot_date"], slot_attempts=out["slot_attempts"])
    assert out2["phase"] == flow.PHASE_ANYTHING_ELSE


def test_slot_sunday_then_valid():
    out = turn(flow.PHASE_SLOT, "this sunday")
    assert "closed on Sundays" in say(out) and out["slot_attempts"] == 1 and out["slot_date"] is None
    out2 = turn(flow.PHASE_SLOT, "tuesday at 11 am", slot_attempts=1)
    assert out2["phase"] == flow.PHASE_ANYTHING_ELSE


def test_slot_outside_hours():
    out = turn(flow.PHASE_SLOT, "tomorrow at 8 pm")
    assert "10 AM to 6 PM" in say(out) and out["slot_date"] == "2026-11-24" and out["slot_time"] is None


def test_slot_gives_up_after_two():
    SAVED.clear()
    out = turn(flow.PHASE_SLOT, "umm", slot_attempts=1)
    assert out["phase"] == flow.PHASE_ANYTHING_ELSE and SAVED[-1][1] == "flexible"


def test_availability_question_not_confirmed():
    out = turn(flow.PHASE_SLOT, "is it available?")
    assert "cannot check availability" in say(out) and out["slot_attempts"] == 1


def test_silence():
    out = turn(flow.PHASE_OFFER, bn.SILENCE)
    assert out["silences"] == 1 and out.get("action") is None
    out = turn(flow.PHASE_OFFER, bn.SILENCE, silences=1)
    assert out["action"] == "end"
    out = turn(flow.PHASE_ANYTHING_ELSE, bn.SILENCE)
    assert out["anything_unclear"] == 1 and out.get("action") is None
    out = turn(flow.PHASE_ANYTHING_ELSE, bn.SILENCE, anything_unclear=1)
    assert out["anything_unclear"] == 2 and "yes or no" in say(out)
    out = turn(flow.PHASE_ANYTHING_ELSE, bn.SILENCE, anything_unclear=2)
    assert out["action"] == "end" and "Take care" in say(out)


def test_anything_else_unclear_and_yes():
    out = turn(flow.PHASE_ANYTHING_ELSE, "hmm")
    assert out["anything_unclear"] == 1 and "say that again" in say(out)
    out = turn(flow.PHASE_ANYTHING_ELSE, "yes")
    assert out["anything_expect_detail"] and "ask" in say(out)
    out = turn(flow.PHASE_ANYTHING_ELSE, bn.SILENCE,
               anything_expect_detail=True, anything_unclear=1)
    assert "yes or no" not in say(out) and out["anything_unclear"] == 2


def test_clear_goodbye_after_detail_prompt_ends_without_classifier():
    from unittest.mock import patch
    for text in (
        "Oh nice, thank you.", "Oh, thank you.",
        "ନାଇଁ ଆଉ କିଛି ପଚାରିବା ପାଇଁ ଚାହୁଁନି Thank you",
        "ନା ନା ମୁଁ କିଛି ପଚାରିବା ପାଇଁ ଚାହୁଁନି Thank you ବାସ୍ ସେତିକି ଥିଲା।",
        "କିଛି ନୁହେଁ।", "नहीं धन्यवाद", "nothing else",
        "ਹਾਂ ਨਹੀਂ, ਧੰਨਵਾਦ।",
        "ନା ନା, ଆଉ କିଛି ଦରକାର ନାହିଁ, ବାସ୍ ସେତିକି ଥିଲା।",
    ):
        with patch.object(bn, "classify_anything_else") as classify:
            out = turn(flow.PHASE_ANYTHING_ELSE, text, anything_expect_detail=True)
        assert out["action"] == "end" and out["phase"] == flow.PHASE_DONE, text
        classify.assert_not_called()


def test_detail_prompt_does_not_drop_new_concern_or_correction():
    from unittest.mock import patch
    for text in ("no, my leg is worse", "nothing else, but will I need surgery?",
                 "actually my left leg", "nothing?"):
        assert not ex.is_clear_followup_done(text)
        with patch.object(bn, "classify_anything_else", return_value="question"), \
             patch.object(bn, "_respond_to_question", return_value="noted") as answer:
            out = turn(flow.PHASE_ANYTHING_ELSE, text, anything_expect_detail=True)
        assert out.get("action") != "end", text
        answer.assert_called_once()


def test_negative_symptom_does_not_end_followup():
    from unittest.mock import patch
    text = "no my leg is still painful"
    assert not ex.is_no(text)
    with patch.object(bn, "classify_anything_else", return_value="question"), \
         patch.object(bn, "_respond_to_question", return_value="noted") as answer:
        out = turn(flow.PHASE_ANYTHING_ELSE, text)
    assert out.get("action") != "end"
    answer.assert_called_once()


def test_unrecognized_followup_never_becomes_an_answer_on_classifier_failure():
    from unittest.mock import patch
    with patch.object(bn, "classify_anything_else", return_value="unclear"), \
         patch.object(bn, "answer_question") as answer:
        out = turn(flow.PHASE_ANYTHING_ELSE, "unintelligible words")
    assert out["anything_unclear"] == 1
    answer.assert_not_called()


def test_followup_question_resets_clarification():
    from unittest.mock import patch
    with patch.object(bn, "classify_anything_else", return_value="question"):
        out = turn(flow.PHASE_ANYTHING_ELSE, "where is the clinic?", anything_unclear=1)
    assert out["anything_unclear"] == 0 and out["anything_rounds"] == 1


def test_anything_else_limit():
    out = turn(flow.PHASE_ANYTHING_ELSE, "what are the fees?", anything_rounds=2)
    assert out["action"] == "end" and "Take care" in say(out)


def test_hindi_odia_lines():
    for lang in ("hi", "or"):
        set_reply_language(lang)
        out = turn(flow.PHASE_SLOT, "kal 4 baje")
        assert out["phase"] == flow.PHASE_ANYTHING_ELSE and "{" not in say(out)
    set_reply_language("en")


def test_clinic_question_in_slot_phase():
    out = turn(flow.PHASE_SLOT, "Clinic କେତେଟାରୁ କେତେଟା ଖୋଲିବ?")
    assert "Bhubaneswar" in say(out) and "team call you" in say(out)
    assert out.get("slot_attempts") is None and "phase" not in out


def test_time_added_after_save_updates_request():
    SAVED.clear()
    out = turn(flow.PHASE_ANYTHING_ELSE, "ସନ୍ଧ୍ୟା ବେଳକୁ 5ଟା", slot_date="2026-11-24")
    assert out["phase"] == flow.PHASE_ANYTHING_ELSE and "Tuesday, 24 November" in say(out)
    assert SAVED and SAVED[-1][0].hhmm == "17:00", SAVED


def test_calendar_dates():
    now = datetime(2026, 11, 22, 14, 31, tzinfo=flow.IST)
    r = ex.extract_slot("ମତେ ଏଇ November 25 ତାରିଖ ସନ୍ଧ୍ୟାବେଳେ 6 ଟା କୁ booking", now, use_llm=False)
    assert r.slot.day == date(2026, 11, 25) and r.slot.hhmm == "18:00", r.slot
    r = ex.extract_slot("25 November at 5 pm", now, use_llm=False)
    assert r.slot.day == date(2026, 11, 25) and r.slot.hhmm == "17:00", r.slot
    r = ex.extract_slot("25th evening", now, use_llm=False)
    assert r.slot.day == date(2026, 11, 25) and r.slot.bucket == "evening", r.slot
    r = ex.extract_slot("at 5 pm", now, use_llm=False)
    assert r.slot.day is None and r.slot.hhmm == "17:00"


def test_suffixes_spoken_numbers_next_next():
    now = datetime(2026, 11, 22, 15, 41, tzinfo=flow.IST)          # Sunday
    r = ex.extract_slot("ମୁଁ ଚାହୁଁଛି ଆମର next next ଶନିବାରେ ସନ୍ଧ୍ୟା ସାତଟା ବେଳକୁ", now, use_llm=False)
    assert r.slot.day == date(2026, 12, 5) and r.slot.hhmm == "19:00", r.slot
    r = ex.extract_slot("next ଶନିବାର ସନ୍ଧ୍ୟା ସାତଟା ବେଳକୁ", now, use_llm=False)
    assert r.slot.day == date(2026, 11, 28) and r.slot.hhmm == "19:00", r.slot
    r = ex.extract_slot("अगले शनिवार शाम सात बजे", now, use_llm=False)
    assert r.slot.day == date(2026, 11, 28) and r.slot.hhmm == "19:00", r.slot
    r = ex.extract_slot("tomorrow at five pm", now, use_llm=False)
    assert r.slot.day == date(2026, 11, 23) and r.slot.hhmm == "17:00", r.slot
    r = ex.extract_slot("କାଲି ସକାଳେ", now, use_llm=False)
    assert r.slot.day == date(2026, 11, 23) and r.slot.bucket == "morning", r.slot


def test_llm_fills_the_missing_part():
    now = datetime(2026, 11, 22, 15, 41, tzinfo=flow.IST)
    ex._llm_slot = lambda text, today: ex.SlotRead(day="2026-11-28", time_24h=None, part_of_day=None)
    try:
        r = ex.extract_slot("evening please", now)          # rules: bucket only, LLM adds the day
        assert r.slot.day == date(2026, 11, 28) and r.slot.bucket == "evening", r.slot
    finally:
        ex._llm_slot = lambda text, today: None


def test_odia_marathi_no_words():
    assert ex.is_no("ନାଇଁ ନାଇଁ ବସ ସେତିକି।")
    assert ex.is_no("नाही नाही नाही")
    assert ex.classify_choice("ନାଇଁ") == "no_booking"


def test_spoken_minutes():
    now = datetime(2026, 12, 10, 16, 0, tzinfo=flow.IST)          # Thursday
    r = ex.extract_slot("କାଲି ସନ୍ଧ୍ୟାବେଳ ଛଅଟା ତିରିଶରେ", now, use_llm=False)
    assert r.slot.day == date(2026, 12, 11) and r.slot.hhmm == "18:30", r.slot
    r = ex.extract_slot("tomorrow six thirty", now, use_llm=False)
    assert r.slot.hhmm == "18:30", r.slot
    r = ex.extract_slot("कल साढ़े छह बजे", now, use_llm=False)
    assert r.slot.hhmm == "18:30", r.slot
    r = ex.extract_slot("tomorrow at half past six", now, use_llm=False)
    assert r.slot.hhmm == "18:30", r.slot
    r = ex.extract_slot("tomorrow quarter to six", now, use_llm=False)
    assert r.slot.hhmm == "17:45", r.slot


def test_short_fragment_not_confirmed():
    now = datetime(2026, 12, 10, 16, 0, tzinfo=flow.IST)
    calls = []
    ex._llm_slot = lambda text, today: calls.append(text) or ex.SlotRead(day=None, refused=True)
    try:
        r = ex.extract_slot("ମତେ", now)
        assert not r.slot.has_day and not r.slot.has_time and not r.refused, r
        assert calls == [], calls
    finally:
        ex._llm_slot = lambda text, today: None


def test_relative_duration():
    now = datetime(2026, 12, 10, 16, 0, tzinfo=flow.IST)          # Thursday 4 PM
    r = ex.extract_slot("after 2 hours", now, use_llm=False)
    assert r.slot.day == date(2026, 12, 10) and r.slot.hhmm == "18:00", r.slot
    r = ex.extract_slot("in 3 hours", now, use_llm=False)
    assert r.slot.hhmm == "19:00", r.slot
    r = ex.extract_slot("2 hours later", now, use_llm=False)
    assert r.slot.hhmm == "18:00", r.slot
    r = ex.extract_slot("2 घंटे बाद", now, use_llm=False)
    assert r.slot.hhmm == "18:00", r.slot
    r = ex.extract_slot("2 ଘଣ୍ଟା ପରେ", now, use_llm=False)
    assert r.slot.hhmm == "18:00", r.slot
    r = ex.extract_slot("after half an hour", now, use_llm=False)
    assert r.slot.hhmm == "16:30", r.slot


if __name__ == "__main__":
    setup_module()
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("PASS", name)
            except Exception as e:  # noqa: BLE001
                failed += 1
                import traceback; traceback.print_exc()
                print("FAIL", name, e)
    sys.exit(1 if failed else 0)
