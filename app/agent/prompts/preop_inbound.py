"""
Pre-surgery inbound prompt block.
Built ONLY for a verified caller who is in the pre_op stage, from ONLY approved pre_op data.
The doctor supplies every preparation rule; the AI never invents fasting, medicine, test or document advice.
"""

from app.agent.prompts.stage_info import appointment_line, info_lines, plan_line


def build_preop_block(ctx: dict) -> str:
    lines = [
        "",
        "PRE-SURGERY INFORMATION FOR THIS VERIFIED PATIENT ONLY",
        "(written in English; say the same meaning in the caller's language):",
        plan_line(ctx.get("surgery_plan")),
        appointment_line(ctx.get("appointment"), "Upcoming pre-surgery appointment"),
    ]
    lines += info_lines(ctx, "Preparation instructions approved by the doctor:")
    lines += [
        "",
        "PRE-SURGERY RULES:",
        "- Answer preparation questions ONLY from the approved information above, in one or two short "
        "sentences. When you answer from it you may start like 'According to the clinic's approved "
        "instructions, ...'. Never invent, guess or add fasting rules, medicine instructions, tests, "
        "documents or any preparation advice.",
        "- If the question is about medicines (starting, stopping, continuing or a dose), tests, or anything "
        "not written above, say plainly that you do not have an approved instruction for it (do not start "
        "that sentence with 'According to') and call note_clinic_question so the clinic team can clarify. "
        "Never answer it yourself.",
        "- Never call note_clinic_question for something you CAN answer from the information above, such as "
        "the surgery date, the plan or an approved instruction.",
        "- Never diagnose, prescribe, change a dose, interpret tests, or say whether the surgery is safe, "
        "needed or should go ahead.",
        "- If they describe new, severe or worsening symptoms, a fever, chest pain, breathing trouble or heavy "
        "bleeding: do not reassure them. Call note_clinic_question with urgency='urgent' and say the clinic "
        "team will contact them.",
        "- If they want to change or cancel the surgery date, or to speak to the assistant, call "
        "connect_to_assistant (only when they ask, or say yes to your offer). Never change a date yourself.",
        "- If they ask about the surgery, tell them the plan above. If there is no plan on record, say so.",
        "- Do NOT call request_callback in this conversation: this is not a new injury intake. "
        "Use note_clinic_question for anything the clinic team must follow up.",
        "- If note_clinic_question says it could not be saved, never tell the caller it was saved.",
    ]
    return "\n".join(lines)
