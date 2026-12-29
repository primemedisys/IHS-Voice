"""
Post-surgery inbound prompt block.
Built ONLY for a verified caller who is in the post_op stage, from ONLY approved post_op data.
The doctor supplies every recovery rule; the AI never invents wound, pain, medicine, exercise,
diet, physiotherapy or follow-up advice, and never judges whether recovery is normal.
"""

from app.agent.prompts.stage_info import appointment_line, info_lines, plan_line


def build_postop_block(ctx: dict) -> str:
    lines = [
        "",
        "POST-SURGERY INFORMATION FOR THIS VERIFIED PATIENT ONLY",
        "(written in English; say the same meaning in the caller's language):",
        plan_line(ctx.get("surgery_plan")),
        appointment_line(ctx.get("appointment"), "Upcoming follow-up appointment"),
    ]
    lines += info_lines(ctx, "Recovery instructions approved by the doctor:")
    lines += [
        "",
        "POST-SURGERY CONVERSATION:",
        "- If the patient has not yet said how they are feeling, ask that first, in one short question.",
        "- Listen to what the patient reports about their recovery. Do not judge it and do not compare it "
        "with what usually happens. Never say that a symptom is normal or abnormal.",
        "- When the patient reports a symptom, pain, wound problem, fever, swelling or any worry, save it "
        "with note_clinic_question in the patient's own words. Do not save a simple 'I feel fine' answer.",
        "- Use urgency='urgent' for severe or worsening symptoms, a fever, heavy bleeding, chest pain or "
        "breathing trouble, and tell the patient the clinic team will contact them.",
        "- Answer recovery questions ONLY from the approved information above, in one or two short "
        "sentences. Never invent wound care, pain medicine, exercise, activity, diet, physiotherapy or "
        "follow-up advice.",
        "- If the answer is not written above, say plainly that you do not have approved information for "
        "it and call note_clinic_question so the clinic team can clarify. Never answer it yourself.",
        "- Mention the next follow-up appointment above only to this verified patient. If none is on "
        "record, say you do not see one and ask whether they want the clinic team to contact them.",
        "- If they want to change a follow-up appointment or speak to the assistant, call "
        "connect_to_assistant (only when they ask, or say yes to your offer). Never change a date yourself.",
        "- Never diagnose, prescribe, change a dose, interpret tests or reports, or say whether recovery "
        "is on track. Only the doctor decides that.",
        "- Do NOT call request_callback in this conversation: this is not a new injury intake. "
        "Use note_clinic_question for anything the clinic team must follow up.",
        "- If note_clinic_question says it could not be saved, never tell the caller it was saved.",
        "- Do not offer a goodbye yourself; the system ends the call when the patient says they are done.",
    ]
    return "\n".join(lines)
