"""
app/agent/graph.py

Inbound call graph: emergency check, identity, then conversation.
"""

from langchain_core.messages import AIMessage, ToolMessage # type: ignore
from langgraph.graph import END, START, StateGraph # type: ignore
from langgraph.prebuilt import ToolNode, tools_condition # type: ignore

from app.agent.booking import flow
from app.agent.booking.nodes import booking_flow, offer_booking
from app.agent.identity.nodes import collect_new_identity, verify_existing_identity
from app.agent.shared.loader import pick_reply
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
    """Phone-matched caller asked for private info: ask for their name, then DOB."""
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

    if (
        state.get("phase") not in flow.BOOKING_PHASES
        and _is_call_closing(_last_user_text(state))
    ):
        return "finish_call"

    return route_conversation(state)


def route_conversation(state: CallState) -> str:
    """Intake questions go to the LLM; once intake is done, code runs the booking flow."""
    if state.get("phase") in flow.BOOKING_PHASES:
        return "booking_flow"
    return "assistant"


def route_after_new_identity(state: CallState) -> str:
    if state.get("identity_stage") == "complete":
        return route_conversation(state)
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


# Any caller saying they are done closes the call at once (OPD, pre-op and post-op alike), unless a
# booking question is still open (the booking flow handles "no" itself). Code decides this, not the LLM.
_CLOSING_PHRASES = (
    # English
    "that's all", "thats all", "that is all", "nothing else", "nothing more", "no more questions",
    "i'm done", "im done", "i am done", "bye", "goodbye", "good bye",
    # Hindi
    "बस इतना ही", "बस इतना", "और कुछ नहीं", "कुछ नहीं चाहिए", "अब कुछ नहीं", "और कोई सवाल नहीं", "अलविदा",
    # Odia
    "ଆଉ କିଛି ନାହିଁ", "ଆଉ କିଛି ଦରକାର ନାହିଁ", "ଦରକାର ନାହିଁ", "ବସ୍ ସେତିକି", "ସେତିକି ଥିଲା", "ସେତିକି",
    "ଆଉ ପ୍ରଶ୍ନ ନାହିଁ", "ବିଦାୟ",
)


def _is_call_closing(text: str) -> bool:
    low = " ".join((text or "").casefold().replace("’", "'").split())
    return bool(low) and any(phrase in low for phrase in _CLOSING_PHRASES)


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
    builder.add_node("verification_locked", verification_locked)
    builder.add_node("assistant", assistant)
    builder.add_node("tools", ToolNode(TOOLS))
    builder.add_node("offer_booking", offer_booking)
    builder.add_node("booking_flow", booking_flow)
    builder.add_node("start_verification", start_verification)
    builder.add_node("connect_assistant", connect_assistant)
    builder.add_node("finish_call", finish_call)

    builder.add_edge(START, "lookup_patient")
    builder.add_edge("lookup_patient", "urgency_check")
    builder.add_conditional_edges(
        "urgency_check",
        route_after_urgency,
        [
            "escalate",
            "verify_existing_identity",
            "collect_new_identity",
            "verification_locked",
            "assistant",
            "booking_flow",
            "finish_call",
        ],
    )
    builder.add_edge("escalate", END)
    builder.add_edge("verify_existing_identity", END)
    builder.add_edge("verification_locked", END)
    builder.add_conditional_edges(
        "collect_new_identity",
        route_after_new_identity,
        ["assistant", "booking_flow", END],
    )

    builder.add_conditional_edges(
        "assistant",
        route_after_assistant,
        ["tools", "offer_booking", END],
    )
    builder.add_conditional_edges(
        "tools",
        route_after_tools,
        ["assistant", "offer_booking", "start_verification", "connect_assistant"],
    )
    builder.add_edge("start_verification", END)
    builder.add_edge("connect_assistant", END)
    builder.add_edge("finish_call", END)
    builder.add_edge("offer_booking", END)
    builder.add_edge("booking_flow", END)

    return builder.compile(checkpointer=checkpointer)
