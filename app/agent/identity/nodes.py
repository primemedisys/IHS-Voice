"""
app/agent/identity/nodes.py

Inbound identity steps. These nodes return state changes for LangGraph.
"""

import logging
import re
from datetime import date, datetime

from langchain_core.messages import AIMessage, HumanMessage # type: ignore

from app.agent.identity.lookup import IdentityTurn, extract_identity_turn, extract_location_turn, quick_new_caller_name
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

# Said right after a successful name + age check, only when the patient has an upcoming appointment.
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

from app.agent.shared.age import quick_age as _quick_age  # noqa: E402
from app.agent.shared.age import quick_confirmation as _quick_confirmation  # noqa: E402
from app.agent.shared.age import ambiguous_confirmation_sound as _ambiguous_confirmation_sound  # noqa: E402


def _last_user_text(state: CallState) -> str:
    for message in reversed(state.get("messages", [])):
        if isinstance(message, HumanMessage):
            return str(message.content)
    return ""


def _extract(text: str, stage: str, *, need_age: bool = False):
    """Return (found, age). Plain age answers skip extraction; None means not understood."""
    if stage == "new_name":
        name = quick_new_caller_name(text)
        if name:
            logger.info("⏱️ [Identity] new caller name fast path (no OpenAI request)")
            return IdentityTurn(full_name=name), None, True
    if need_age:
        quick = _quick_age(text)
        if quick is not None:
            return None, quick, True
    found = extract_identity_turn(text, stage)
    if found is None:
        return None, None, False
    return found, found.age, True


# ==================================================
# NEW CALLER
# ==================================================

_NEW_IDENTITY_LINES = {
    "en": ("Your name is {name} and you are {age} years old, right?",
           "Where are you calling from?", "Sorry, could you tell me the area you are calling from?",
           "What is your correct full name or age?"),
    "hi": ("आपका नाम {name} है और आपकी उम्र {age} वर्ष है, सही है?",
           "आप किस इलाके से फ़ोन कर रहे हैं?", "माफ़ कीजिए, आप किस इलाके से फ़ोन कर रहे हैं?",
           "कृपया अपना सही नाम या उम्र बताइए।"),
    "or": ("ଆପଣଙ୍କ ନାମ {name} ଏବଂ ବୟସ {age} ବର୍ଷ, ଠିକ୍ କି?",
           "ଆପଣ କେଉଁ ଅଞ୍ଚଳରୁ ଫୋନ୍ କରୁଛନ୍ତି?", "କ୍ଷମା କରନ୍ତୁ, ଆପଣ କେଉଁ ଅଞ୍ଚଳରୁ ଫୋନ୍ କରୁଛନ୍ତି?",
           "ଦୟାକରି ଆପଣଙ୍କ ଠିକ୍ ନାମ କିମ୍ବା ବୟସ କହିବେ?"),
}


def _new_line(index: int, **kwargs) -> str:
    return _NEW_IDENTITY_LINES.get(current_language(), _NEW_IDENTITY_LINES["en"])[index].format(**kwargs)


def collect_new_identity(state: CallState) -> dict:
    """Collect a new caller's name and age, confirm the age once, then hand over to intake."""
    name = state.get("given_name")
    age = state.get("given_age")
    stage = state.get("identity_stage")
    if stage not in ("new_name", "new_age", "new_confirm_age", "new_location"):
        stage = "new_name" if not name else ("new_age" if age is None else "new_confirm_age")

    text = _last_user_text(state)

    if stage == "new_location":
        found_location = extract_location_turn(text)
        if found_location is None:
            return {"messages": [AIMessage(_new_line(2))]}
        if not found_location.location and not found_location.refused:
            return {"messages": [AIMessage(_new_line(2))]}
        return {
            "identity_stage": "complete",
            "identity_status": "not_required",
            "location": found_location.location.strip() if found_location.location else None,
            "messages": [AIMessage(pick_reply("ask_how_help"))],
        }

    if stage == "new_confirm_age":
        if _ambiguous_confirmation_sound(text):
            return {"messages": [AIMessage(_new_line(0, name=name, age=age))]}
        quick = _quick_confirmation(text)
        found = None
        # Only full yes/no utterances bypass extraction; corrections still need it.
        if quick == "unclear":
            found = extract_identity_turn(text, "new_confirm_age")
            if found is None:
                return {"messages": [AIMessage(_new_line(0, name=name, age=age))]}
            if found.refused:
                return {"identity_status": "refused", "identity_stage": "declined",
                        "messages": [AIMessage(pick_reply("identity_refused"))]}
            quick = found.confirmation
        if quick == "no":
            corrected_name = (found.full_name if found else None) or name
            corrected_age = found.age if found and found.age is not None else age
            if corrected_name != name or corrected_age != age:
                return {
                    "given_name": corrected_name, "given_age": corrected_age,
                    "identity_stage": "new_confirm_age",
                    "messages": [AIMessage(_new_line(0, name=corrected_name, age=corrected_age))],
                }
            return {
                "identity_stage": "new_confirm_age",
                "messages": [AIMessage(_new_line(3))],
            }
        if found and ((found.full_name and found.full_name != name)
                      or (found.age is not None and found.age != age)):
            name = found.full_name or name
            age = found.age if found.age is not None else age
            return {"given_name": name, "given_age": age, "identity_stage": "new_confirm_age",
                    "messages": [AIMessage(_new_line(0, name=name, age=age))]}
        if quick != "yes":
            if found and (found.full_name or found.age is not None):
                name = found.full_name or name
                age = found.age if found.age is not None else age
                return {"given_name": name, "given_age": age, "identity_stage": "new_confirm_age",
                        "messages": [AIMessage(_new_line(0, name=name, age=age))]}
            return {"messages": [AIMessage(_new_line(0, name=name, age=age))]}

        # Age confirmed once: save it with the month/year it was recorded. DOB is never asked.
        return {
            "identity_stage": "new_location",
            "identity_status": "not_required",
            "patient_name": name,
            "given_name": name,
            "given_age": age,
            "age_recorded_on": date.today().isoformat(),
            "messages": [AIMessage(_new_line(1))],
        }

    found, found_age, ok = _extract(text, stage, need_age=(stage == "new_age"))
    if not ok:
        return {"messages": [AIMessage(pick_reply("not_understood"))]}
    if found is not None and found.refused:
        return {
            "identity_status": "refused",
            "identity_stage": "declined",
            "messages": [AIMessage(pick_reply("identity_refused"))],
        }

    name = (found.full_name if found else None) or name
    age = found_age if found_age is not None else age

    if not name:
        return {
            "identity_stage": "new_name",
            "given_age": age,
            "messages": [AIMessage(pick_reply("new_ask_name"))],
        }

    if age is None:
        return {
            "identity_stage": "new_age",
            "given_name": name,
            "messages": [AIMessage(pick_reply("new_ask_age"))],
        }

    return {
        "identity_stage": "new_confirm_age",
        "identity_status": "pending",
        "given_name": name,
        "given_age": age,
        "messages": [AIMessage(_new_line(0, name=name, age=age))],
    }


# ==================================================
# EXISTING PATIENT
# ==================================================

def verify_existing_identity(state: CallState) -> dict:
    """Confirm the caller, then verify separately supplied name and age (within one year)."""
    stage = state.get("identity_stage") or "confirm_name"
    if stage not in ("confirm_name", "verify_name", "verify_age", "verify_confirm_age"):
        stage = "confirm_name"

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

    if stage == "verify_confirm_age":
        age = state.get("given_age")
        quick = _quick_confirmation(text)
        found = None
        if quick == "unclear":
            found = extract_identity_turn(text, "verify_confirm_age")
            if found is None:
                return {"messages": [AIMessage(pick_reply("confirm_age").format(age=age))]}
            if found.refused:
                return {"identity_status": "refused",
                        "messages": [AIMessage(pick_reply("identity_refused"))]}
            quick = found.confirmation
        if quick == "no":
            return {
                "identity_stage": "verify_age",
                "given_age": None,
                "messages": [AIMessage(pick_reply("age_retry"))],
            }
        if quick != "yes":
            return {"messages": [AIMessage(pick_reply("confirm_age").format(age=age))]}
        return _finish_existing_verification(state)

    found, found_age, ok = _extract(text, stage, need_age=(stage == "verify_age"))
    if not ok:
        return {"messages": [AIMessage(pick_reply("not_understood"))]}

    if found is not None and found.refused:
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

    name = (found.full_name if found else None) or state.get("given_name")
    age = found_age if found_age is not None else state.get("given_age")

    if not name:
        return {
            "identity_stage": "verify_name",
            "given_age": age,
            "messages": [AIMessage(pick_reply("verify_ask_name"))],
        }

    if age is None:
        return {
            "identity_stage": "verify_age",
            "given_name": name,
            "messages": [AIMessage(pick_reply("verify_ask_age"))],
        }

    # Confirm the age back once before checking it against the record.
    return {
        "identity_stage": "verify_confirm_age",
        "identity_status": "pending",
        "given_name": name,
        "given_age": age,
        "messages": [AIMessage(pick_reply("confirm_age").format(age=age))],
    }


def _finish_existing_verification(state: CallState) -> dict:
    """The caller confirmed name + age: compare with the patient record (age tolerance ±1 year)."""
    name = state.get("given_name")
    age = state.get("given_age")
    try:
        with get_session() as db:
            patient = db.get(Patient, state.get("patient_id"))
            matched = patient is not None and patient_service.verify(patient, name, age)
            registered_name = patient.full_name if patient else ""
            patient_location = getattr(patient, "location", None) if patient else None
    except Exception:
        logger.exception("Could not verify patient identity")
        return {"messages": [AIMessage(pick_reply("error"))]}

    if matched:
        first_name = registered_name.split()[0]
        reply = (
            _verified_line(state.get("patient_id"), first_name)
            or pick_reply("verified").format(first_name=first_name)
        )
        if not patient_location:
            reply = f"{reply} {_new_line(1)}"
        return {
            "is_verified": True,
            "identity_status": "verified",
            "identity_stage": "complete",
            "patient_name": registered_name,
            "location": patient_location,
            "location_pending": not bool(patient_location),
            "given_name": None,
            "given_age": None,
            "messages": [AIMessage(reply)],
        }

    attempts = state.get("verify_attempts", 0) + 1
    failed = attempts >= MAX_VERIFY_ATTEMPTS

    return {
        "verify_attempts": attempts,
        "identity_status": "failed" if failed else "pending",
        "identity_stage": "verify_name",
        "given_name": None,
        "given_age": None,
        "messages": [
            AIMessage(
                pick_reply("identity_failed_offer" if failed else "verify_retry")
            )
        ],
    }


def collect_existing_location(state: CallState) -> dict:
    """Optionally save a verified patient's area without overwriting a staff edit."""
    if not state.get("is_verified") or not state.get("patient_id"):
        return {"location_pending": False}
    found = extract_location_turn(_last_user_text(state))
    location = found.location.strip()[:200] if found and found.location else None
    if location:
        try:
            from sqlalchemy import update
            with get_session() as db:
                db.execute(
                    update(Patient)
                    .where(Patient.id == state["patient_id"], Patient.location.is_(None))
                    .values(location=location)
                )
        except Exception:
            logger.exception("Could not save verified patient's location")
    # Preserve the caller's full message for the assistant, including any question.
    return {"location_pending": False}
