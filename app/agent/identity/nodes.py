"""
app/agent/identity/nodes.py

Inbound identity steps. These nodes return state changes for LangGraph.
"""

import logging
from datetime import datetime

from langchain_core.messages import AIMessage, HumanMessage # type: ignore

from app.agent.identity.lookup import extract_identity_turn
from app.agent.shared.loader import current_language, pick_reply
from app.agent.shared.spoken import IST, spoken_date, spoken_time
from app.domain import stages as S
from app.agent.intake.nodes import MAX_VERIFY_ATTEMPTS
from app.agent.state import CallState
from app.database import get_session
from app.models.patient import Patient
from app.services.shared import patient_context
from app.services.shared import patients as patient_service
from app.services.shared import stages as stage_service
from app.services.shared import surgery_plans

logger = logging.getLogger(__name__)

# Said right after a successful name + date-of-birth check, only when the patient has an upcoming appointment.
_APPOINTMENT_LINES = {
    "en": "Thank you, {first_name}. You already have an appointment with the doctor on {date} at {time}. Do you have any question? I can also connect you to our assistant.",
    "hi": "धन्यवाद, {first_name} जी। आपका डॉक्टर के साथ {date} को {time} पर पहले से अपॉइंटमेंट है। क्या आपका कोई सवाल है? मैं आपको हमारे असिस्टेंट से भी जोड़ सकती हूँ।",
    "or": "ଧନ୍ୟବାଦ, {first_name}। ଡାକ୍ତରଙ୍କ ସହ {date} ରେ {time} ଆପଣଙ୍କର ଆଗରୁ ଏକ ଆପଏଣ୍ଟମେଣ୍ଟ ଅଛି। ଆପଣଙ୍କର କିଛି ପ୍ରଶ୍ନ ଅଛି କି? ମୁଁ ଆପଣଙ୍କୁ ଆମ ଆସିଷ୍ଟାଣ୍ଟଙ୍କ ସହ ମଧ୍ୟ ଯୋଗ କରିପାରିବି।",
}

_APPOINTMENT_UNAVAILABLE = {
    "en": "I cannot check your appointment right now. Please contact the clinic team.",
    "hi": "मैं अभी आपका अपॉइंटमेंट नहीं देख पा रही हूँ। कृपया क्लिनिक टीम से संपर्क करें।",
    "or": "ମୁଁ ଏବେ ଆପଣଙ୍କ ଆପଏଣ୍ଟମେଣ୍ଟ ଦେଖିପାରୁ ନାହିଁ। ଦୟାକରି କ୍ଲିନିକ୍ ଟିମ୍ ସହ ଯୋଗାଯୋଗ କରନ୍ତୁ।",
}


# Said right after verification to a PRE-OP patient whose surgery date is on record.
_SURGERY_LINES = {
    "en": "Thank you, {first_name}. Your surgery is planned for {date}. I can help with the preparation information approved by the clinic. What would you like to know?",
    "hi": "धन्यवाद, {first_name} जी। आपकी सर्जरी {date} को निर्धारित है। मैं क्लिनिक द्वारा अनुमोदित तैयारी की जानकारी में आपकी मदद कर सकती हूँ। आप क्या जानना चाहेंगे?",
    "or": "ଧନ୍ୟବାଦ, {first_name}। ଆପଣଙ୍କ ଅସ୍ତ୍ରୋପଚାର {date} ରେ ନିର୍ଧାରିତ ଅଛି। କ୍ଲିନିକ୍ ଅନୁମୋଦିତ ପ୍ରସ୍ତୁତି ସୂଚନା ବିଷୟରେ ମୁଁ ସାହାଯ୍ୟ କରିପାରିବି। ଆପଣ କଣ ଜାଣିବାକୁ ଚାହାଁନ୍ତି?",
}


# Said right after verification to a POST-OP patient whose surgery date is on record.
_POSTOP_LINES = {
    "en": "Thank you, {first_name}. Your surgery was on {date}. How are you feeling now?",
    "hi": "धन्यवाद, {first_name} जी। आपकी सर्जरी {date} को हुई थी। अब आप कैसा महसूस कर रहे हैं?",
    "or": "ଧନ୍ୟବାଦ, {first_name}। ଆପଣଙ୍କ ଅସ୍ତ୍ରୋପଚାର {date} ରେ ହୋଇଥିଲା। ଏବେ ଆପଣ କେମିତି ଅନୁଭବ କରୁଛନ୍ତି?",
}

# Said right after verification to a POST-OP patient when no surgery date is on record.
_POSTOP_NO_DATE_LINES = {
    "en": "Thank you, {first_name}. How are you feeling after your surgery?",
    "hi": "धन्यवाद, {first_name} जी। सर्जरी के बाद अब आप कैसा महसूस कर रहे हैं?",
    "or": "ଧନ୍ୟବାଦ, {first_name}। ଅସ୍ତ୍ରୋପଚାର ପରେ ଏବେ ଆପଣ କେମିତି ଅନୁଭବ କରୁଛନ୍ତି?",
}


def _postop_line(patient_id: int, first_name: str) -> str:
    language = current_language()
    plan = surgery_plans.get_plan(patient_id) or {}
    day = plan.get("actual_date") or plan.get("planned_date")
    if not day:
        return _POSTOP_NO_DATE_LINES.get(language, _POSTOP_NO_DATE_LINES["en"]).format(first_name=first_name)
    from datetime import date

    when = date.fromisoformat(day)
    spoken = spoken_date(datetime(when.year, when.month, when.day, 12, 0, tzinfo=IST), language)
    return _POSTOP_LINES.get(language, _POSTOP_LINES["en"]).format(first_name=first_name, date=spoken)


def _surgery_line(patient_id: int, first_name: str) -> str | None:
    plan = surgery_plans.get_plan(patient_id)
    if not plan or not plan.get("planned_date"):
        return None
    from datetime import date

    language = current_language()
    when = date.fromisoformat(plan["planned_date"])
    spoken = spoken_date(datetime(when.year, when.month, when.day, 12, 0, tzinfo=IST), language)
    return _SURGERY_LINES.get(language, _SURGERY_LINES["en"]).format(first_name=first_name, date=spoken)


def _verified_line(patient_id: int | None, first_name: str) -> str | None:
    """What a verified patient hears first, by stage. None means the normal 'how can I help' line."""
    try:
        stage = stage_service.resolve_patient_stage(patient_id) if patient_id else S.OPD
    except Exception:
        logger.exception("Could not resolve the patient's stage")
        stage = S.OPD
    if stage == S.PRE_OP:
        try:
            return _surgery_line(patient_id, first_name)
        except Exception:
            logger.exception("Could not look up the surgery plan")
            return None
    if stage == S.POST_OP:
        if not patient_id:
            return None
        try:
            return _postop_line(patient_id, first_name)
        except Exception:
            logger.exception("Could not look up the surgery plan")
            return None
    return _appointment_line(patient_id, first_name)


def _appointment_line(patient_id: int | None, first_name: str) -> str | None:
    """The 'you already have an appointment' sentence, or None (no upcoming appointment, or a lookup problem)."""
    try:
        upcoming = patient_context.next_appointment(patient_id)
    except Exception:
        logger.exception("Could not look up the patient's appointment")
        language = current_language()
        return _APPOINTMENT_UNAVAILABLE.get(language, _APPOINTMENT_UNAVAILABLE["en"])
    if not upcoming:
        return None
    language = current_language()
    when = upcoming["appointment_at"]
    return _APPOINTMENT_LINES.get(language, _APPOINTMENT_LINES["en"]).format(
        first_name=first_name, date=spoken_date(when, language), time=spoken_time(when))


# ==================================================
# HELPERS
# ==================================================

_CONFIRM_YES = {"ହଁ", "ଆଜ୍ଞା", "ହଁ ମୁଁ", "yes", "yeah", "हाँ", "हां", "जी हाँ", "जी हां"}
_CONFIRM_NO = {"ନା", "ନାହିଁ", "no", "नहीं", "नही"}

def _quick_confirmation(text: str) -> str:
    """Obvious yes/no words never need the LLM."""
    reply = " ".join((text or "").casefold().strip().strip("?.!,। ").split())
    if reply in _CONFIRM_YES or reply.startswith(("ହଁ", "ଆଜ୍ଞା", "yes", "yeah", "हाँ", "हां")):
        return "yes"
    if reply in _CONFIRM_NO or reply.startswith(("ନା", "ନାହିଁ", "no", "नहीं", "नही")):
        return "no"
    return "unclear"

def _last_user_text(state: CallState) -> str:
    for message in reversed(state.get("messages", [])):
        if isinstance(message, HumanMessage):
            return str(message.content)
    return ""


# ==================================================
# NEW CALLER
# ==================================================

def collect_new_identity(state: CallState) -> dict:
    """Collect a new caller's name and DOB, one question at a time."""
    name = state.get("given_name")
    dob = state.get("given_dob")
    stage = "new_name" if not name else "new_dob"

    found = extract_identity_turn(_last_user_text(state), stage)
    if found is None:
        return {"messages": [AIMessage(pick_reply("not_understood"))]}

    if found.refused:
        return {
            "identity_status": "refused",
            "identity_stage": "declined",
            "messages": [AIMessage(pick_reply("identity_refused"))],
        }

    name = found.full_name or name
    dob = found.date_of_birth or dob

    if not name:
        return {
            "identity_stage": "new_name",
            "given_dob": dob,
            "messages": [AIMessage(pick_reply("new_ask_name"))],
        }

    if not dob:
        return {
            "identity_stage": "new_dob",
            "given_name": name,
            "messages": [AIMessage(pick_reply("new_ask_dob"))],
        }

    # The graph will continue to the assistant to ask about the concern.
    return {
        "identity_stage": "complete",
        "identity_status": "not_required",
        "patient_name": name,
        "given_name": name,
        "given_dob": dob,
    }


# ==================================================
# EXISTING PATIENT
# ==================================================

def verify_existing_identity(state: CallState) -> dict:
    """Confirm the caller, then verify a separately supplied name and DOB."""
    stage = state.get("identity_stage") or "confirm_name"
    if stage not in ("confirm_name", "verify_name", "verify_dob"):
        stage = "confirm_name"

    # found = extract_identity_turn(_last_user_text(state), stage)
    
    text = _last_user_text(state)

    if stage == "confirm_name":
        quick = _quick_confirmation(text)
        if quick == "yes":
            return {
                "name_confirmed": True,
                "identity_status": "pending",
                "identity_stage": "verify_name",
                "messages": [AIMessage(pick_reply("verify_ask_name"))],
            }
        if quick == "no":
            return {
                "identity_status": "failed",
                "name_confirmed": False,
                "messages": [AIMessage(pick_reply("someone_else_answering"))],
            }

    found = extract_identity_turn(text, stage)
    
    if found is None:
        return {"messages": [AIMessage(pick_reply("not_understood"))]}

    if found.refused:
        return {
            "identity_status": "refused",
            "messages": [AIMessage(pick_reply("identity_refused"))],
        }

    if stage == "confirm_name":
        if found.third_party or found.confirmation == "no":
            return {
                "identity_status": "failed",
                "name_confirmed": False,
                "messages": [AIMessage(pick_reply("someone_else_answering"))],
            }

        if found.confirmation != "yes":
            return {"messages": [AIMessage(pick_reply("not_understood"))]}

        return {
            "name_confirmed": True,
            "identity_status": "pending",
            "identity_stage": "verify_name",
            "messages": [AIMessage(pick_reply("verify_ask_name"))],
        }

    name = found.full_name or state.get("given_name")
    dob = found.date_of_birth or state.get("given_dob")

    if not name:
        return {
            "identity_stage": "verify_name",
            "given_dob": dob,
            "messages": [AIMessage(pick_reply("verify_ask_name"))],
        }

    if not dob:
        return {
            "identity_stage": "verify_dob",
            "given_name": name,
            "messages": [AIMessage(pick_reply("verify_ask_dob"))],
        }

    try:
        with get_session() as db:
            patient = db.get(Patient, state.get("patient_id"))
            matched = patient is not None and patient_service.verify(patient, name, dob)
            registered_name = patient.full_name if patient else ""
    except Exception:
        logger.exception("Could not verify patient identity")
        return {"messages": [AIMessage(pick_reply("error"))]}

    if matched:
        first_name = registered_name.split()[0]
        reply = (
            _verified_line(state.get("patient_id"), first_name)
            or pick_reply("verified").format(first_name=first_name)
        )
        return {
            "is_verified": True,
            "identity_status": "verified",
            "identity_stage": "complete",
            "patient_name": registered_name,
            "given_name": None,
            "given_dob": None,
            "messages": [AIMessage(reply)],
        }

    attempts = state.get("verify_attempts", 0) + 1
    failed = attempts >= MAX_VERIFY_ATTEMPTS

    return {
        "verify_attempts": attempts,
        "identity_status": "failed" if failed else "pending",
        "identity_stage": "verify_name",
        "given_name": None,
        "given_dob": None,
        "messages": [
            AIMessage(
                pick_reply("identity_failed_offer" if failed else "verify_retry")
            )
        ],
    }
