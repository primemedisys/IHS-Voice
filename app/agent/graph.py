"""
app/agent/graph.py

Inbound call graph: emergency check, identity, then conversation.
"""

import re

from langchain_core.messages import AIMessage, ToolMessage # type: ignore
from langgraph.graph import END, START, StateGraph # type: ignore
from langgraph.prebuilt import ToolNode, tools_condition # type: ignore

from app.agent.booking import flow
from app.agent.booking.nodes import booking_flow, offer_booking
from app.agent.identity.nodes import collect_existing_location, collect_new_identity, verify_existing_identity
from app.agent.shared.loader import current_language, load_clinic, pick_reply
from app.agent.shared.clinic_questions import is_clinic_address_only
from app.agent.shared.closing import is_standalone_closing
from app.agent.intake.nodes import (
    MAX_VERIFY_ATTEMPTS,
    _last_user_text,
    assistant,
    escalate,
    lookup_patient,
    urgency_check,
)
from app.agent.state import CallState
from app.domain import stages as S
from app.services.shared import stages as stage_service
from app.agent.intake.tools import TOOLS
from app.agent.intake.fast_questions import ask_missing_intake, fast_question_field


# ==================================================
# SMALL NODES
# ==================================================

def verification_locked(state: CallState) -> dict:
    """Keep unverified callers out of the normal patient conversation."""
    reply = (
        "identity_refused"
        if state.get("identity_status") == "refused"
        else "verify_failed"
    )
    return {"messages": [AIMessage(pick_reply(reply))]}


# ==================================================
# ROUTING (which step comes next)
# ==================================================

def start_verification(state: CallState) -> dict:
    """Phone-matched caller asked for private info: ask for their name, then age."""
    return {
        "verify_requested": True,
        "identity_status": "pending",
        "identity_stage": "verify_name",
        "name_confirmed": True,
        "messages": [AIMessage(pick_reply("verify_ask_name"))],
    }


def connect_assistant(state: CallState) -> dict:
    """The caller asked for the assistant: connect now when the clinic is open, else take a callback slot.
    The phone layer reads action='receptionist' and does the transfer (same path as the booking offer)."""
    if flow.is_open_now():
        return {
            "messages": [AIMessage(pick_reply("receptionist_connecting"))],
            "phase": flow.PHASE_TRANSFERRING,
            "action": "receptionist",
            "silences": 0,
        }
    return {
        "messages": [AIMessage(pick_reply("clinic_closed_now"))],
        "phase": flow.PHASE_SLOT,
        "slot_attempts": 0,
        "silences": 0,
    }


def finish_call(state: CallState) -> dict:
    """The caller clearly said they have nothing more: say the clinic's goodbye and hang up.
    The phone layer reads action='end', speaks this final line without interruption, then ends the call."""
    return {
        "messages": [AIMessage(pick_reply("goodbye_final"))],
        "phase": flow.PHASE_DONE,
        "action": "end",
        "silences": 0,
    }


def answer_clinic_address(state: CallState) -> dict:
    """Answer an unambiguous public address question from active clinic config."""
    address = load_clinic().get("address")
    if not isinstance(address, str) or not address.strip():
        return {"messages": [AIMessage(pick_reply("not_understood"))]}
    templates = {
        "en": "The clinic address is: {address}.",
        "hi": "क्लिनिक का पता है: {address}।",
        "or": "କ୍ଲିନିକ୍ ଠିକଣା ହେଲା: {address}।",
    }
    return {"messages": [AIMessage(templates.get(current_language(), templates["en"]).format(address=address.strip()))]}


def greet_again(state: CallState) -> dict:
    """Respond to a greeting without asking the model to choose a language."""
    return {"messages": [AIMessage(pick_reply("ask_how_help"))]}


def route_after_urgency(state: CallState) -> str:
    """Emergency first, followed by the appropriate identity path."""
    if state.get("turn_level") == "emergency":
        return "escalate"

    needs_verify = (
        state.get("caller_type") == "existing"
        and not state.get("is_verified")
        and (not state.get("approved_phone_match") or state.get("verify_requested"))
    )
    if needs_verify:
        locked = (
            state.get("verify_attempts", 0) >= MAX_VERIFY_ATTEMPTS
            or state.get("identity_status") in ("failed", "refused")
        )
        if locked:
            # a phone-matched caller keeps the general conversation, without private data
            if state.get("approved_phone_match"):
                return route_conversation(state)
            return "verification_locked"
        return "verify_existing_identity"

    if state.get("caller_type") == "new":
        if state.get("identity_status") == "refused":
            return "verification_locked"
        if state.get("identity_stage") != "complete":
            return "collect_new_identity"

    if state.get("is_verified") and state.get("location_pending"):
        return "collect_existing_location"

    if state.get("phase") not in flow.BOOKING_PHASES:
        text = _last_user_text(state)
        if _is_call_closing(text):
            # "Nothing else" can answer a treatment question, rather than end
            # the call. Let intake save it unless there is an explicit goodbye.
            if not (_treatment_question_pending(state) and not _explicit_goodbye(text)):
                return "finish_call"

    if state.get("phase") not in flow.BOOKING_PHASES:
        text = _last_user_text(state)
        if is_clinic_address_only(text):
            return "answer_clinic_address"
        if text.strip().casefold().strip(" .!?।") in {"hello", "hi"}:
            return "greet_again"

    return route_conversation(state)


def route_conversation(state: CallState) -> str:
    """Intake questions go to the LLM; once intake is done, code runs the booking flow."""
    if state.get("phase") in flow.BOOKING_PHASES:
        return "booking_flow"
    return "assistant"


def route_after_new_identity(state: CallState) -> str:
    # The identity node already spoke the fixed line for this turn ('ask how I may help'
    # after confirmation). Never let the LLM answer the confirmation word in the same turn.
    return END


def _in_surgical_stage(state: CallState) -> bool:
    """A verified pre-op / post-op patient is asking about their preparation or recovery, not doing an
    injury intake, so the 'would you like to book an appointment?' safety net must not interrupt them."""
    if not (state.get("is_verified") and state.get("patient_id")):
        return False
    try:
        return stage_service.resolve_patient_stage(state["patient_id"]) in S.EPISODE_STAGES
    except Exception:
        return False


def _is_call_closing(text: str) -> bool:
    return is_standalone_closing(text)


_TREATMENT_QUESTION = re.compile(
    r"\b(?:treatment|medicine|medication|x[\s-]?ray|bandage|plaster)\b|"
    r"ଚିକିତ୍ସା|ଔଷଧ|ଏକ୍ସ.?ରେ|ଦବା|इलाज|दवा|एक्स.?रे",
    re.IGNORECASE,
)


def _treatment_question_pending(state: CallState) -> bool:
    for message in reversed(state.get("messages") or []):
        if isinstance(message, AIMessage) and not getattr(message, "tool_calls", None):
            text = message.content if isinstance(message.content, str) else ""
            return "?" in text and bool(_TREATMENT_QUESTION.search(text))
    return False


def _explicit_goodbye(text: str) -> bool:
    words = set(re.sub(r"[.,!।;:]+", " ", (text or "").casefold()).split())
    return bool(words & {"bye", "goodbye", "ବିଦାୟ", "अलविदा"})


def route_after_assistant(state: CallState) -> str:
    """Tool call -> run it. A plain reply -> speak it, unless the caller keeps
    dodging the intake questions for too long."""
    if tools_condition(state) == "tools":
        return "tools"
    if state.get("intake_turns", 0) >= flow.MAX_INTAKE_TURNS and not _in_surgical_stage(state):
        return "offer_booking"
    return END


def route_after_tools(state: CallState) -> str:
    """When the saved intake is complete, the fixed booking offer is spoken
    instead of another LLM reply."""
    for message in reversed(state["messages"]):
        if isinstance(message, ToolMessage):
            name = getattr(message, "name", "")
            if name == "request_identity_verification":
                locked = (
                    state.get("verify_attempts", 0) >= MAX_VERIFY_ATTEMPTS
                    or state.get("identity_status") in ("failed", "refused")
                )
                return "assistant" if locked else "start_verification"
            if name == "connect_to_assistant":
                # only when the caller really agreed (the tool says "NOT connected" otherwise)
                return "connect_assistant" if str(message.content).startswith("Connecting") else "assistant"
            if name == "request_callback" and "Intake complete" in str(message.content):
                return "offer_booking"
            if (name == "request_callback"
                    and state.get("intake_turns", 0) < flow.MAX_INTAKE_TURNS
                    and fast_question_field(state, log_reason=True)):
                return "ask_missing_intake"
            continue
        if isinstance(message, AIMessage):
            break
    return "assistant"

# ==================================================
# BUILDING THE GRAPH
# ==================================================

def build_graph(checkpointer):
    """Build the inbound call graph: urgency check, identity, intake with tools, then the booking phases."""
    builder = StateGraph(CallState)

    builder.add_node("lookup_patient", lookup_patient)
    builder.add_node("urgency_check", urgency_check)
    builder.add_node("escalate", escalate)
    builder.add_node("verify_existing_identity", verify_existing_identity)
    builder.add_node("collect_new_identity", collect_new_identity)
    builder.add_node("collect_existing_location", collect_existing_location)
    builder.add_node("verification_locked", verification_locked)
    builder.add_node("assistant", assistant)
    builder.add_node("tools", ToolNode(TOOLS))
    builder.add_node("ask_missing_intake", ask_missing_intake)
    builder.add_node("offer_booking", offer_booking)
    builder.add_node("booking_flow", booking_flow)
    builder.add_node("start_verification", start_verification)
    builder.add_node("connect_assistant", connect_assistant)
    builder.add_node("finish_call", finish_call)
    builder.add_node("answer_clinic_address", answer_clinic_address)
    builder.add_node("greet_again", greet_again)

    builder.add_edge(START, "lookup_patient")
    builder.add_edge("lookup_patient", "urgency_check")
    builder.add_conditional_edges(
        "urgency_check",
        route_after_urgency,
        [
            "escalate",
            "verify_existing_identity",
            "collect_new_identity",
            "collect_existing_location",
            "verification_locked",
            "assistant",
            "booking_flow",
            "finish_call",
            "answer_clinic_address",
            "greet_again",
        ],
    )
    builder.add_edge("escalate", END)
    builder.add_edge("verify_existing_identity", END)
    builder.add_edge("collect_existing_location", "assistant")
    builder.add_edge("verification_locked", END)
    builder.add_conditional_edges(
        "collect_new_identity",
        route_after_new_identity,
        [END],
    )

    builder.add_conditional_edges(
        "assistant",
        route_after_assistant,
        ["tools", "offer_booking", END],
    )
    builder.add_conditional_edges(
        "tools",
        route_after_tools,
        ["assistant", "offer_booking", "start_verification", "connect_assistant", "ask_missing_intake"],
    )
    builder.add_edge("ask_missing_intake", END)
    builder.add_edge("start_verification", END)
    builder.add_edge("connect_assistant", END)
    builder.add_edge("finish_call", END)
    builder.add_edge("answer_clinic_address", END)
    builder.add_edge("greet_again", END)
    builder.add_edge("offer_booking", END)
    builder.add_edge("booking_flow", END)

    return builder.compile(checkpointer=checkpointer)
