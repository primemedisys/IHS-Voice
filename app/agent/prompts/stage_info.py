"""
Shared pieces of the stage prompt blocks (pre-op, post-op). Only a VERIFIED caller ever reaches these.
"""

from app.agent.shared.spoken import IST


def plan_line(plan: dict | None) -> str:
    """The surgery plan as one line of facts for the prompt (English)."""
    if not plan:
        return "Surgery plan: none on record."
    parts = [f"procedure: {plan.get('procedure_name')}"]
    for key, label in (("planned_date", "planned date"), ("actual_date", "surgery date"),
                       ("surgeon", "surgeon"), ("hospital", "hospital")):
        if plan.get(key):
            parts.append(f"{label}: {_pretty(plan[key])}")
    if plan.get("status"):
        parts.append(f"status: {plan['status']}")
    return "Surgery plan: " + "; ".join(parts) + "."


def _pretty(value) -> str:
    """'2026-12-20' -> '20 December 2026'. Anything else is returned as text."""
    text = str(value)
    try:
        from datetime import date

        day = date.fromisoformat(text)
        return f"{day.day} {day.strftime('%B %Y')}"
    except ValueError:
        return text


def appointment_line(appointment: dict | None, label: str = "Upcoming appointment") -> str:
    if not appointment:
        return f"{label}: none on record."
    when = appointment["appointment_at"].astimezone(IST)
    return f"{label}: {when.day} {when.strftime('%B %Y')} at {when.strftime('%I:%M %p').lstrip('0')} (Indian time)."


def facts_text(ctx: dict) -> str:
    """Every approved fact the agent may use for this patient, as plain text (used to check answerability)."""
    lines = [plan_line(ctx.get("surgery_plan")), appointment_line(ctx.get("appointment"))]
    lines += info_lines(ctx, "Approved instructions:")
    return "\n".join(lines)


def info_lines(ctx: dict, instructions_title: str) -> list[str]:
    """The approved instructions and Q&A of the patient's current stage."""
    lines: list[str] = []
    instructions = ctx.get("instructions") or []
    questions = ctx.get("questions") or []
    if instructions:
        lines.append(instructions_title)
        lines += [f"- {i['text']}" for i in instructions]
    if questions:
        lines.append("Approved questions and answers:")
        lines += [f"Q: {q['question']}\nA: {q['answer']}" for q in questions]
    if not instructions and not questions:
        lines.append("(no approved instructions or questions saved for this stage)")
    return lines
