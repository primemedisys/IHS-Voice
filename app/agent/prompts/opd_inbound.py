"""
Patient-specific prompt block for inbound calls.
Only a VERIFIED existing patient gets approved instructions / Q&A in the prompt.
"""

import logging

from app.agent.prompts.postop_inbound import build_postop_block
from app.agent.prompts.preop_inbound import build_preop_block
from app.agent.shared.spoken import IST
from app.domain import stages as S
from app.services.shared.patient_context import build_opd_context

logger = logging.getLogger(__name__)


def build_patient_block(state: dict) -> str:
    if not (
        state.get("caller_type") == "existing"
        and state.get("is_verified")
        and state.get("patient_id")
    ):
        return ""
    try:
        ctx = build_opd_context(state["patient_id"], verified=True)
    except Exception:
        logger.exception("❌ [Prompt] Could not load patient context")
        return ("\nPatient information could not be checked. Do not say there is no appointment. "
                "Tell the patient the information is temporarily unavailable and offer clinic staff help.")

    stage = ctx.get("stage", S.OPD)
    if stage == S.PRE_OP:
        return build_preop_block(ctx)
    if stage == S.POST_OP:
        return build_postop_block(ctx)

    instructions = ctx.get("instructions") or []
    questions = ctx.get("questions") or []
    appointment = ctx.get("appointment")

    lines = [
        "",
        "DOCTOR-APPROVED INFORMATION FOR THIS VERIFIED PATIENT ONLY",
        "(written in English; say the same meaning in the caller's language):",
    ]
    if appointment:
        when = appointment["appointment_at"].astimezone(IST)
        lines.append(
            f"Upcoming appointment with the doctor: {when.day} {when.strftime('%B %Y')} at "
            f"{when.strftime('%I:%M %p').lstrip('0')} (Indian time)."
        )
    else:
        lines.append("Upcoming appointment with the doctor: none on record.")
    if instructions:
        lines.append("Instructions from the doctor:")
        lines += [f"- {i['text']}" for i in instructions]
    if questions:
        lines.append("Approved questions and answers:")
        lines += [f"Q: {q['question']}\nA: {q['answer']}" for q in questions]
    if not instructions and not questions:
        lines.append("(none saved for this patient)")
    lines += [
        "- Answer this patient's personal questions ONLY from the information above, directly, in one or two "
        "short sentences. Do not call request_callback for a question you can answer from it.",
        "- If it is not written above, say you do not have that information and save "
        "the question for the team with request_callback. Never guess or invent.",
        "- Patient-reported details are not doctor instructions. Never diagnose, "
        "change medicines or interpret tests.",
        "- If they ask about their appointment, tell them the date and time written above (say the month "
        "name in the caller's language). If none is on record, say you do not see an upcoming "
        "appointment and ASK whether they want to be connected to the assistant. Never invent or "
        "change an appointment yourself.",
        "- Call connect_to_assistant ONLY when the caller asks to speak to the assistant or receptionist, "
        "asks to change, cancel, reschedule or book an appointment, or says yes to your offer to connect "
        "them. Never call it before they have said yes to an offer.",
    ]
    return "\n".join(lines)
