"""
app/agent/booking/nodes.py
──────────────────────────
The end of the inbound call, decided by code (not by the LLM).

Graph nodes:
    offer_booking   intake just finished -> fixed line: "book an appointment? connect you now?"
    booking_flow    handles the caller's answer in the phases offer / slot / anything_else

Output contract (what the phone layer reads):
    messages[-1]   what the bot says
    action         None | "receptionist" (connect to the assistant) | "end" (say it, then hang up)
    phase          where the call is now (see flow.py)

The LLM is used only to answer a clinic question; every other sentence is a fixed reply.
A node never crashes the call: on any failure the caller hears an approved line.
"""

import logging
import re

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, trim_messages  # type: ignore

from app.agent.booking import flow
from app.agent.booking.extractors import (
    classify_anything_else, classify_choice, extract_slot, is_clear_followup_done, is_no,
)
from app.agent.shared.loader import current_language, pick_reply
from app.agent.intake.prompts import build_system_prompt
from app.agent.shared.safe_response import contains_internal_output
from app.agent.state import CallState

logger = logging.getLogger(__name__)

# The phone layer sends this as the "caller message" when the caller stayed silent.
SILENCE = "[[silence]]"

_ANYTHING_CLARIFY = {
    "en": ("Sorry, I didn't understand. Could you please say that again?",
           "Do you have another question? Please say yes or no.",
           "Sorry, I couldn't understand. Please call the clinic if you need more help. Take care.",
           "What would you like to ask?"),
    "hi": ("माफ़ कीजिए, मैं समझ नहीं पाई। कृपया फिर से कहेंगे?",
           "क्या आपका कोई और सवाल है? कृपया हाँ या नहीं में बताइए।",
           "माफ़ कीजिए, मैं समझ नहीं पाई। मदद के लिए कृपया क्लिनिक को कॉल करें। अपना ख्याल रखिए।",
           "आप क्या पूछना चाहेंगे?"),
    "or": ("କ୍ଷମା କରନ୍ତୁ, ମୁଁ ବୁଝିପାରିଲି ନାହିଁ। ଦୟାକରି ଆଉଥରେ କହିବେ?",
           "ଆପଣଙ୍କର ଆଉ କିଛି ପ୍ରଶ୍ନ ଅଛି କି? ଦୟାକରି ହଁ କିମ୍ବା ନା କୁହନ୍ତୁ।",
           "କ୍ଷମା କରନ୍ତୁ, ମୁଁ ବୁଝିପାରିଲି ନାହିଁ। ସାହାଯ୍ୟ ପାଇଁ ଦୟାକରି କ୍ଲିନିକକୁ ଫୋନ୍ କରନ୍ତୁ। ନିଜର ଯତ୍ନ ନିଅନ୍ତୁ।",
           "ଆପଣ କଣ ପଚାରିବାକୁ ଚାହାଁନ୍ତି?"),
}

_SLOT_SAVE_FAILED = {
    "en": "Sorry, I could not save your request. Please contact the clinic directly. Take care.",
    "hi": "माफ़ कीजिए, मैं आपका अनुरोध सेव नहीं कर पाई। कृपया सीधे क्लिनिक से संपर्क करें। अपना ख्याल रखिए।",
    "or": "କ୍ଷମା କରନ୍ତୁ, ମୁଁ ଆପଣଙ୍କ ଅନୁରୋଧ ସେଭ୍ କରିପାରିଲି ନାହିଁ। ଦୟାକରି ସିଧାସଳଖ କ୍ଲିନିକ୍ ସହ ଯୋଗାଯୋଗ କରନ୍ତୁ। ନିଜର ଯତ୍ନ ନିଅନ୍ତୁ।",
}

_MEDICAL_QUESTION = re.compile(
    r"\b(?:surgery|surgical|operation|medicine|medication|medicines|treatment|"
    r"x[\s-]?ray|mri|scan|fracture)\b|"
    r"सर्जरी|ऑपरेशन|दवा|इलाज|एक्स.?रे|जाँच|"
    r"ସର୍ଜରୀ|ସର୍ଜେରୀ|ଅପରେସନ|ଔଷଧ|ଚିକିତ୍ସା|ଏକ୍ସ.?ରେ|ଏକ୍ସରେ",
    re.IGNORECASE,
)
_CLINICAL_SAVED = {
    "en": "The doctor can advise you after examining you. I have noted your question for the team.",
    "hi": "जाँच के बाद डॉक्टर आपको बता पाएंगे। मैंने आपका सवाल टीम के लिए नोट कर लिया है।",
    "or": "ପରୀକ୍ଷା ପରେ ଡାକ୍ତର ଆପଣଙ୍କୁ କହିପାରିବେ। ମୁଁ ଆପଣଙ୍କ ପ୍ରଶ୍ନ ଟିମ୍ ପାଇଁ ନୋଟ୍ କରିଛି।",
}
_CLINICAL_NOT_SAVED = {
    "en": "Sorry, I could not save your question. Please contact the clinic directly.",
    "hi": "माफ़ कीजिए, मैं आपका सवाल सेव नहीं कर पाई। कृपया सीधे क्लिनिक से संपर्क करें।",
    "or": "କ୍ଷମା କରନ୍ତୁ, ମୁଁ ଆପଣଙ୍କ ପ୍ରଶ୍ନ ସେଭ୍ କରିପାରିଲି ନାହିଁ। ଦୟାକରି କ୍ଲିନିକ୍ ସହ ଯୋଗାଯୋଗ କରନ୍ତୁ।",
}
_CALLBACK_ASK = {
    "en": "Could you please tell me when our team should call you about your request?",
    "hi": "कृपया बताएँ, आपके अनुरोध के बारे में हमारी टीम आपको कब कॉल करे?",
    "or": "ଆପଣଙ୍କ ଅନୁରୋଧ ବିଷୟରେ ଆମ ଟିମ୍ ଆପଣଙ୍କୁ କେବେ ଫୋନ୍ କରିବେ, ଦୟାକରି କହିବେ କି?",
}
_TRANSFER_UNCERTAIN_LINES = {
    "en": "I could not confirm the connection. What day and time would you prefer for an appointment?",
    "hi": "मैं कनेक्शन की पुष्टि नहीं कर पाई। अपॉइंटमेंट के लिए आप कौन सा दिन और समय चाहेंगे?",
    "or": "ସଂଯୋଗ ହୋଇଛି କି ନାହିଁ ମୁଁ ନିଶ୍ଚିତ କରିପାରିଲି ନାହିଁ। ଆପଏଣ୍ଟମେଣ୍ଟ ପାଇଁ ଆପଣ କେଉଁ ଦିନ ଓ ସମୟ ଚାହୁଁଛନ୍ତି?",
}
_CALLBACK_SAVED = {
    "en": "I have noted your preferred callback time: {slot}. Is there anything else?",
    "hi": "मैंने आपको कॉल करने का समय नोट किया है: {slot}। क्या मैं और मदद कर सकती हूँ?",
    "or": "ଆପଣଙ୍କୁ ଫୋନ୍ କରିବା ପାଇଁ ଏହି ସମୟ ନୋଟ୍ କରିଛି: {slot}। ଆଉ କିଛି ସାହାଯ୍ୟ କରିପାରିବି କି?",
}
_CALLBACK_FLEXIBLE = {
    "en": "I have noted your callback request. Is there anything else?",
    "hi": "मैंने आपके कॉल के अनुरोध को नोट कर लिया है। क्या मैं और मदद कर सकती हूँ?",
    "or": "ମୁଁ ଆପଣଙ୍କ ଫୋନ୍ ଅନୁରୋଧ ନୋଟ୍ କରିଛି। ଆଉ କିଛି ସାହାଯ୍ୟ କରିପାରିବି କି?",
}
_ASK_SLOT_KIND = {
    "en": "Is that the time for our team to call you, or the time you want the appointment?",
    "hi": "क्या यह हमारी टीम के फोन करने का समय है, या आपके अपॉइंटमेंट का समय?",
    "or": "ଏହି ସମୟରେ ଆମ ଟିମ୍ ଆପଣଙ୍କୁ ଫୋନ୍ କରିବେ, ନା ଆପଣ ଆପଏଣ୍ଟମେଣ୍ଟ ଚାହୁଁଛନ୍ତି?",
}
_APPOINTMENT_WORD = re.compile(
    r"\b(?:appointment|booking|visit)\b|अपॉइंटमेंट|मिलने|ଆପଏଣ୍ଟମେଣ୍ଟ|ଦେଖା କରିବା",
    re.IGNORECASE,
)
_APPOINTMENT_REQUEST = re.compile(
    r"\b(?:want|need|book|booking|schedule)\b|"
    r"चाहिए|चाहता|चाहती|बुक|"
    r"ଦରକାର|ଚାହୁଁ|ବୁକ୍",
    re.IGNORECASE,
)
_APPOINTMENT_CHANGE = re.compile(
    r"\b(?:cancel|reschedule|change)\b|रद्द|बदल|ରଦ୍ଦ|ବଦଳ",
    re.IGNORECASE,
)
_CALLBACK_WORD = re.compile(
    r"\b(?:call|callback|phone|ring)\b|कॉल|फोन|ଫୋନ୍|ଫୋନ|କଲ୍|କଲ",
    re.IGNORECASE,
)


def _localized(lines: dict[str, str]) -> str:
    return lines.get(current_language(), lines["en"])


def _slot_prompt(state: CallState) -> str:
    return _localized(_CALLBACK_ASK) if state.get("slot_purpose") == "callback" else pick_reply("ask_slot")



# ==================================================
# SMALL HELPERS
# ==================================================

def _last_user_text(state: CallState) -> str:
    for message in reversed(state["messages"]):
        if isinstance(message, HumanMessage):
            return message.content or ""
    return ""


def _out(text: str, **updates) -> dict:
    return {"messages": [AIMessage(text)], **updates}


def _slot_from_state(state: CallState) -> flow.Slot:
    day = state.get("slot_date")
    from datetime import date

    return flow.Slot(
        day=date.fromisoformat(day) if day else None,
        hhmm=state.get("slot_time"),
        bucket=state.get("slot_bucket"),
    )


def _slot_updates(slot: flow.Slot) -> dict:
    return {
        "slot_date": slot.day.isoformat() if slot.day else None,
        "slot_time": slot.hhmm,
        "slot_bucket": slot.bucket,
    }


def _save_slot(state: CallState, config, slot: flow.Slot, text: str) -> bool:
    """Save the request; a save failure is logged and the call still continues."""
    from app.services.inbound.booking_request import save_preferred_slot

    cfg = (config or {}).get("configurable") or {}
    call_id = cfg.get("thread_id", "")
    phone = cfg.get("caller_phone") or state.get("caller_phone", "")
    try:
        return save_preferred_slot(call_id, phone, slot, text)
    except Exception:
        logger.exception("❌ [Booking] save_preferred_slot failed for %s", call_id)
        return False


def _save_callback_slot(state: CallState, config, slot: flow.Slot, text: str) -> bool:
    from app.services.inbound.booking_request import save_preferred_callback
    cfg = (config or {}).get("configurable") or {}
    try:
        return save_preferred_callback(
            cfg.get("thread_id", ""), cfg.get("caller_phone") or state.get("caller_phone", ""), slot, text
        )
    except Exception:
        logger.exception("Could not save requested callback time")
        return False

def answer_question(state: CallState) -> str:
    """Answer one clinic question from the approved information, in 1-2 short sentences."""
    from app.agent.llm import get_llm

    try:
        recent = trim_messages(
            state["messages"], strategy="last", token_counter=len, max_tokens=12, start_on="human"
        )
        system = build_system_prompt(state) + (
            "\n\nRIGHT NOW: answer only the caller's latest question in one or two short sentences, "
            "using the approved clinic information. Do not ask any question. Do not offer an "
            "appointment or a transfer. If the answer is not in the approved information, say the "
            "clinic team can help. Do not claim that you saved or noted a question."
        )
        reply = get_llm().invoke([SystemMessage(system)] + recent)
        content = getattr(reply, "content", "")
        if contains_internal_output(content):
            logger.warning("[Booking] Blocked internal-format content from a model response")
            return pick_reply("not_understood")
        text = (content or "").strip()
        return text or pick_reply("not_understood")
    except Exception:
        logger.exception("❌ [Booking] clinic answer failed")
        return pick_reply("not_understood")


def _respond_to_question(state: CallState, config) -> str:
    """Save clear medical questions before saying they were noted."""
    question = _last_user_text(state).strip()
    if not _MEDICAL_QUESTION.search(question):
        return answer_question(state)
    from app.agent.intake.tools import ANSWERABLE, note_clinic_question
    language = current_language()
    safe_state = dict(state)
    if not state.get("is_verified"):
        safe_state["patient_id"] = None
    try:
        result = note_clinic_question.func(question=question, state=safe_state, config=config or {})
    except Exception:
        logger.exception("Could not save booking-phase medical question")
        result = ""
    if result == ANSWERABLE:
        return answer_question(state)
    lines = _CLINICAL_SAVED if result == "Saved for the clinic team." else _CLINICAL_NOT_SAVED
    return lines.get(language, lines["en"])


# ==================================================
# NODE: intake finished -> make the booking offer
# ==================================================

def offer_booking(state: CallState):
    return _out(
        pick_reply("offer_booking"),
        phase=flow.PHASE_OFFER,
        action=None,
        offer_attempts=0,
        silences=0,
        slot_purpose=None, slot_date=None, slot_time=None, slot_bucket=None,
    )


# ==================================================
# NODE: the caller's answer in each booking phase
# ==================================================

def booking_flow(state: CallState, config=None):
    phase = state.get("phase")
    text = _last_user_text(state).strip()
    try:
        if phase == flow.PHASE_OFFER:
            return _on_offer(state, config, text)
        if phase == flow.PHASE_SLOT:
            return _on_slot(state, config, text)
        if phase == flow.PHASE_SLOT_KIND:
            return _on_slot_kind(state, config, text)
        if phase == flow.PHASE_ANYTHING_ELSE:
            return _on_anything_else(state, config, text)
    except Exception:
        logger.exception("❌ [Booking] flow failed in phase %s", phase)
        return _out(pick_reply("close_team_will_call"), phase=flow.PHASE_DONE, action="end")
    return _out(pick_reply("goodbye_final"), phase=flow.PHASE_DONE, action="end")


def _close_flexible(state: CallState, config, text_for_team: str = "flexible") -> dict:
    """Default close: save "flexible" and end with one merged line."""
    save = _save_callback_slot if state.get("slot_purpose") == "callback" else _save_slot
    if not save(state, config, flow.Slot(flexible=True), text_for_team):
        return _out(_SLOT_SAVE_FAILED.get(current_language(), _SLOT_SAVE_FAILED["en"]),
                    phase=flow.PHASE_DONE, action="end", silences=0)
    if state.get("slot_purpose") == "callback":
        return _out(_localized(_CALLBACK_FLEXIBLE), phase=flow.PHASE_ANYTHING_ELSE, silences=0)
    return _out(pick_reply("close_team_will_call"), phase=flow.PHASE_DONE, action="end", silences=0)


def _on_offer(state: CallState, config, text: str) -> dict:
    """The caller answers the booking offer: yes goes to the transfer, call-me-later goes to the slot
    question, no booking goes to "anything else?", a clinic question is answered and the offer re-asked."""
    silences = state.get("silences", 0)
    if text == SILENCE:
        if silences + 1 >= flow.MAX_SILENCES:
            return _close_flexible(state, config)
        return _out(pick_reply("offer_unclear"), silences=silences + 1)

    choice = classify_choice(text)

    # An appointment request and a callback can both be present in one turn.
    # Do not drop the time or guess which one it belongs to.
    if (choice != "no_booking" and _APPOINTMENT_WORD.search(text)
            and _APPOINTMENT_REQUEST.search(text) and not _APPOINTMENT_CHANGE.search(text)
            and (choice == "callback" or _CALLBACK_WORD.search(text))):
        said = extract_slot(text, use_llm=False)
        if said.slot.has_day or said.slot.has_time:
            purpose = "callback" if _CALLBACK_WORD.search(text) else "appointment"
            return _on_slot({**state, "slot_purpose": purpose, "slot_attempts": 0},
                            config, text)

    if choice == "transfer":
        if flow.is_open_now():
            return _out(
                pick_reply("receptionist_connecting"),
                phase=flow.PHASE_TRANSFERRING, action="receptionist", silences=0,
            )
        return _out(
            pick_reply("clinic_closed_now"),
            phase=flow.PHASE_SLOT, slot_purpose="appointment", slot_attempts=0, silences=0,
        )

    if choice == "callback":
        return _out(_localized(_CALLBACK_ASK), phase=flow.PHASE_SLOT, slot_purpose="callback",
                    slot_attempts=0, silences=0, slot_date=None, slot_time=None, slot_bucket=None)

    if choice == "no_booking":
        return _out(
            pick_reply("no_booking"), phase=flow.PHASE_ANYTHING_ELSE, anything_rounds=0,
            anything_unclear=0, anything_expect_detail=False, silences=0,
            slot_purpose=None, slot_date=None, slot_time=None, slot_bucket=None,
        )

    if choice == "question":
        answer = _respond_to_question(state, config)
        return _out(f"{answer} {pick_reply('reask_offer')}", silences=0)

    attempts = state.get("offer_attempts", 0) + 1
    if attempts >= flow.MAX_OFFER_ATTEMPTS:
        # Still unclear: the safest default is the callback path.
        return _out(_localized(_CALLBACK_ASK), phase=flow.PHASE_SLOT, slot_purpose="callback",
                    slot_attempts=0, silences=0, slot_date=None, slot_time=None, slot_bucket=None)
    return _out(pick_reply("offer_unclear"), offer_attempts=attempts, silences=0)


def _on_slot(state: CallState, config, text: str) -> dict:
    """The caller gives (or fails to give) the day and time they would like. Validates against the clinic
    hours, never confirms availability, and after two failed tries saves a flexible request."""
    lang = current_language()
    attempts = state.get("slot_attempts", 0)
    silences = state.get("silences", 0)

    if text == SILENCE:
        if silences + 1 >= flow.MAX_SILENCES:
            return _finalize_slot(state, config, _slot_from_state(state), lang)
        return _out(_slot_prompt(state) if state.get("slot_purpose") == "callback"
                    else pick_reply("ask_slot_again"), silences=silences + 1)

    result = extract_slot(text)

    if result.clinic_question and not (result.slot.has_day or result.slot.has_time):
        # A question about the clinic is answered; it does not use up a day/time attempt.
        return _out(f"{_respond_to_question(state, config)} {_slot_prompt(state)}", silences=0)

    if result.refused or (result.flexible and not result.slot.has_day):
        if result.refused and state.get("slot_purpose") == "callback":
            return _out(pick_reply("no_booking"), phase=flow.PHASE_ANYTHING_ELSE, silences=0)
        return _finalize_slot(state, config, flow.Slot(flexible=True), lang)

    # Merge with what an earlier answer already gave (the day first, then the time).
    previous = _slot_from_state(state)
    slot = flow.Slot(
        day=result.slot.day or previous.day,
        hhmm=result.slot.hhmm or previous.hhmm,
        bucket=result.slot.bucket or previous.bucket,
        flexible=result.slot.flexible,
    )
    if slot.hhmm:
        slot.bucket = None

    was_callback = state.get("slot_purpose") == "callback"
    appointment = bool(_APPOINTMENT_WORD.search(text)) if was_callback else False
    callback = bool(_CALLBACK_WORD.search(text)) if was_callback else False
    if appointment and not callback:
        state = {**state, "slot_purpose": "appointment"}

    problem = flow.validate_slot(slot)
    if problem:
        attempts += 1
        if attempts >= flow.MAX_SLOT_ATTEMPTS:
            return _finalize_slot(state, config, flow.Slot(flexible=True), lang)
        # Forget only the part that was wrong, keep the rest.
        if problem == "outside_hours":
            slot.hhmm, slot.bucket = None, None
        else:
            slot.day = None
        key = {"closed_day": "slot_closed_day", "outside_hours": "slot_outside_hours", "past": "slot_past"}[problem]
        return _out(pick_reply(key), slot_attempts=attempts, silences=0,
                    slot_purpose=state.get("slot_purpose"), **_slot_updates(slot))

    if was_callback and (slot.has_day or slot.has_time):
        if (appointment and callback) or (not appointment and not callback and ("?" in text or result.asks_availability)):
            return _out(_localized(_ASK_SLOT_KIND), phase=flow.PHASE_SLOT_KIND,
                        slot_attempts=0, silences=0, **_slot_updates(slot))

    if slot.has_day and slot.has_time:
        out = _finalize_slot(state, config, slot, lang)
        out["slot_purpose"] = state.get("slot_purpose")
        return out

    if not slot.has_day and not slot.has_time:
        attempts += 1
        if attempts >= flow.MAX_SLOT_ATTEMPTS:
            return _finalize_slot(state, config, flow.Slot(flexible=True), lang)
        key = "slot_availability" if result.asks_availability else "ask_slot_again"
        return _out(pick_reply(key), slot_attempts=attempts, silences=0)

    # Only one of day / time so far: ask for the other one.
    attempts += 1
    if attempts >= flow.MAX_SLOT_ATTEMPTS:
        return _finalize_slot(state, config, slot, lang)
    key = "ask_slot_time" if slot.has_day else "ask_slot_day"
    return _out(pick_reply(key), slot_attempts=attempts, silences=0,
                slot_purpose=state.get("slot_purpose"), **_slot_updates(slot))


def _on_slot_kind(state: CallState, config, text: str) -> dict:
    """Do not guess whether an ambiguous time is for a call or a visit."""
    appointment = bool(_APPOINTMENT_WORD.search(text))
    callback = bool(_CALLBACK_WORD.search(text))
    if appointment != callback:
        purpose = "appointment" if appointment else "callback"
        slot = _slot_from_state(state)
        problem = flow.validate_slot(slot)
        if problem:
            if problem == "outside_hours":
                slot.hhmm, slot.bucket = None, None
            else:
                slot.day = None
            key = {"closed_day": "slot_closed_day", "outside_hours": "slot_outside_hours", "past": "slot_past"}[problem]
            return _out(pick_reply(key), phase=flow.PHASE_SLOT, slot_purpose=purpose,
                        slot_attempts=0, silences=0, **_slot_updates(slot))
        if not (slot.has_day and slot.has_time):
            key = "ask_slot_time" if slot.has_day else "ask_slot_day"
            return _out(pick_reply(key), phase=flow.PHASE_SLOT, slot_purpose=purpose,
                        slot_attempts=0, silences=0)
        result = _finalize_slot({**state, "slot_purpose": purpose}, config,
                                slot, current_language())
        result["slot_purpose"] = purpose
        return result
    attempts = state.get("slot_attempts", 0) + 1
    if attempts >= flow.MAX_SLOT_ATTEMPTS:
        return _out(_SLOT_SAVE_FAILED.get(current_language(), _SLOT_SAVE_FAILED["en"]),
                    phase=flow.PHASE_DONE, action="end")
    return _out(_localized(_ASK_SLOT_KIND), phase=flow.PHASE_SLOT_KIND, slot_attempts=attempts)


def _finalize_slot(state: CallState, config, slot: flow.Slot, lang: str) -> dict:
    """Save the request and move on to 'anything else'."""
    phrase = flow.describe_slot(slot, lang)
    flexible = not phrase
    save = _save_callback_slot if state.get("slot_purpose") == "callback" else _save_slot
    saved = save(state, config, slot, "flexible" if flexible else phrase)
    if not saved:
        logger.error("❌ [Booking] slot request could not be saved")
        return _out(_SLOT_SAVE_FAILED.get(lang, _SLOT_SAVE_FAILED["en"]),
                    phase=flow.PHASE_DONE, action="end", silences=0)
    if state.get("slot_purpose") == "callback":
        reply = _localized(_CALLBACK_FLEXIBLE) if flexible else _localized(_CALLBACK_SAVED).format(slot=phrase)
    else:
        reply = pick_reply("slot_saved_flexible") if flexible else pick_reply("slot_saved").format(slot=phrase)
    return _out(
        reply,
        phase=flow.PHASE_ANYTHING_ELSE, anything_rounds=0, anything_unclear=0,
        anything_expect_detail=False, silences=0,
        slot_attempts=0, **_slot_updates(slot),
    )


def _on_anything_else(state: CallState, config, text: str) -> dict:
    """The caller answers "anything else?": answer a clinic question, update the saved slot if they
    add one, or say the final goodbye and end the call."""
    rounds = state.get("anything_rounds", 0)
    unclear = state.get("anything_unclear", 0)
    lines = _ANYTHING_CLARIFY.get(current_language(), _ANYTHING_CLARIFY["en"])

    if text != SILENCE and (
        is_clear_followup_done(text)
        or (not state.get("anything_expect_detail") and is_no(text))
    ):
        return _out(pick_reply("goodbye_final"), phase=flow.PHASE_DONE, action="end")

    # The caller adds or corrects the day/time ("6 in the evening"): update the saved request.
    said = extract_slot(text, use_llm=False) if text != SILENCE else None
    if said and (said.slot.has_day or said.slot.has_time):
        out = _on_slot({**state, "slot_attempts": 0}, config, text)
        out.setdefault("phase", flow.PHASE_SLOT)
        out["anything_unclear"] = 0
        return out

    intent = "unclear" if text == SILENCE else classify_anything_else(text)
    if intent == "unclear":
        if unclear >= 2:
            return _out(lines[2], phase=flow.PHASE_DONE, action="end", anything_unclear=0)
        line = lines[0] if state.get("anything_expect_detail") else lines[unclear]
        return _out(line, anything_unclear=unclear + 1, silences=0)
    if intent == "yes":
        return _out(lines[3], anything_unclear=0, anything_expect_detail=True, silences=0)

    answer = _respond_to_question(state, config)
    rounds += 1
    if rounds >= flow.MAX_ANYTHING_ROUNDS:
        return _out(f"{answer} {pick_reply('goodbye_final')}", phase=flow.PHASE_DONE, action="end")
    return _out(
        f"{answer} {pick_reply('ask_anything_else')}", anything_rounds=rounds,
        anything_unclear=0, anything_expect_detail=False, silences=0
    )


# ==================================================
# RESUME: the assistant did not pick up, the bot is back on the line
# ==================================================

def resume_after_failed_transfer() -> dict:
    """State changes + line to speak when the transfer failed and the bot rejoins the call."""
    return {
        "phase": flow.PHASE_SLOT,
        "slot_purpose": "appointment",
        "action": None,
        "slot_attempts": 0,
        "silences": 0,
        "line": pick_reply("assistant_unavailable"),
    }


def resume_after_uncertain_transfer() -> dict:
    """Ask for a preferred time without claiming the assistant was unavailable."""
    info = resume_after_failed_transfer()
    info["line"] = _localized(_TRANSFER_UNCERTAIN_LINES)
    return info
