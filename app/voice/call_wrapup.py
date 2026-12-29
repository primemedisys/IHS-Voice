"""Helpers for inbound call completion and receptionist transfer."""

import logging
from sqlalchemy import select

from app.database import get_session
from app.models.callback import Callback
from app.models.inbound_inquiry import InboundInquiry
from app.services.inbound.inquiries import upsert_inquiry
from app.services.shared.callers import set_identity

logger = logging.getLogger(__name__)

# ==================================================
# CALL SNAPSHOT
# ==================================================

def save_snapshot(
    call_id: str,
    phone: str,
    state: dict,
    current_text: str = "",
    caller_turns: list[str] | None = None,
    **fields,
) -> bool:
    """Save known information. The summary contains caller statements."""
    if not call_id:
        return False

    if caller_turns is not None:
        lines = list(caller_turns)
    else:
        lines = []
        for message in state.get("messages", []):
            if getattr(message, "type", "") == "human" and isinstance(message.content, str):
                lines.append(message.content)
        if current_text and (not lines or lines[-1] != current_text):
            lines.append(current_text)

    caller_type = state.get("caller_type")
    verified = bool(state.get("is_verified"))

    info = {
        "patient_type": caller_type,
        "patient_id": state.get("patient_id") if verified else None,
        "name": state.get("given_name") if caller_type == "new" else (
            state.get("patient_name") if verified else None
        ),
        "location": state.get("location") if caller_type == "new" else None,
        "date_of_birth": state.get("given_dob") if caller_type == "new" else None,
        "age": state.get("given_age") if caller_type == "new" else None,
        "age_recorded_on": state.get("age_recorded_on") if caller_type == "new" else None,
        "identity_status": state.get("identity_status"),
        "condition": state.get("condition"),
        "symptoms": state.get("symptoms"),
        "started_when": state.get("started_when"),
        "severity": state.get("severity"),
        "prior_treatment": state.get("prior_treatment"),
        "wants_appointment": state.get("wants_appointment"),
        "wants_receptionist": state.get("wants_receptionist"),
    }

    if lines:
        info["summary"] = "Caller statements:\n" + "\n".join(lines)

    # info.update(fields)
    # return upsert_inquiry(call_id, phone, **info)
    
    info.update(fields)
    saved = upsert_inquiry(call_id, phone, **info)
    set_identity(phone, info.get("name"), info.get("date_of_birth"),
                 age=info.get("age"), age_recorded_on=info.get("age_recorded_on"),
                 location=info.get("location"))   # keep the person's latest identity
    return saved


# ==================================================
# TRANSFER TO THE RECEPTIONIST
# ==================================================

def mark_transfer_not_started(call_id: str) -> bool:
    """Keep the request for follow-up if dialing did not start."""
    return upsert_inquiry(
        call_id,
        transfer_status="not_started",
        outcome="needs_followup",
    )


def mark_transfer_unknown(call_id: str) -> str | None:
    """Record an ambiguous handoff without overwriting a confirmed provider result."""
    if not call_id:
        return None
    try:
        with get_session() as db:
            inquiry = db.scalar(
                select(InboundInquiry).where(InboundInquiry.call_id == call_id).with_for_update()
            )
            if not inquiry:
                logger.error("No inquiry available for uncertain receptionist transfer")
                return None
            if inquiry.transfer_status in ("connected", "failed", "not_started"):
                return inquiry.transfer_status
            inquiry.transfer_status = "unknown"
            inquiry.outcome = "needs_followup"
            task = db.scalar(
                select(Callback).where(
                    Callback.call_id == call_id,
                    Callback.status == "pending",
                    Callback.reason == "transfer_unknown",
                ).limit(1)
            )
            if not task:
                db.add(Callback(
                    call_id=call_id, caller_id=inquiry.caller_id, phone=inquiry.phone,
                    name=inquiry.name, date_of_birth=inquiry.date_of_birth,
                    age=inquiry.age, age_recorded_on=inquiry.age_recorded_on,
                    issue="Transfer outcome unconfirmed; staff should check Plivo before follow-up.",
                    urgency="routine", status="pending", reason="transfer_unknown",
                ))
            from app.models.call_summary import CallSummary
            from app.services.inbound.summary_transfer import apply_transfer_status
            summary = db.scalar(select(CallSummary).where(CallSummary.call_id == call_id))
            if summary:
                summary.summary = apply_transfer_status(summary.summary, "unknown")
        return "unknown"
    except Exception:
        logger.exception("Could not record uncertain receptionist transfer")
        return None


def finish_receptionist_attempt(call_id: str, answered: bool) -> bool:
    """Save the dial result and ensure an unanswered call has a callback."""
    if not call_id:
        return False

    try:
        with get_session() as db:
            inquiry = db.scalar(
                select(InboundInquiry)
                .where(InboundInquiry.call_id == call_id)
                .with_for_update()
            )

            if not inquiry:
                logger.error("No inquiry available for receptionist result: %s", call_id)
                return False

            # Repeated provider callbacks must not create duplicate callbacks.
            if inquiry.transfer_status in ("connected", "failed"):
                return True

            if answered:
                inquiry.transfer_status = "connected"
                inquiry.outcome = "transferred"
                # Close only transfer-specific fallback tasks. Other patient
                # questions or callback requests must remain visible to staff.
                for row in db.scalars(
                    select(Callback).where(
                        Callback.call_id == call_id,
                        Callback.status == "pending",
                        Callback.reason.in_(("transfer_unknown", "receptionist_unavailable")),
                    )
                ):
                    row.status = "done"
            else:
                inquiry.transfer_status = "failed"
                inquiry.outcome = "needs_followup"

                pending = db.scalar(
                    select(Callback).where(
                        Callback.call_id == call_id,
                        Callback.status == "pending",
                        Callback.reason.in_(("transfer_unknown", "receptionist_unavailable")),
                    ).limit(1)
                )

                if pending and pending.reason == "transfer_unknown":
                    pending.reason = "receptionist_unavailable"
                    pending.issue = "Receptionist unavailable; follow up on the inbound inquiry."
                elif not pending:
                    db.add(Callback(
                        call_id=call_id,
                        caller_id=inquiry.caller_id,
                        phone=inquiry.phone,
                        name=inquiry.name,
                        date_of_birth=inquiry.date_of_birth,
                        age=inquiry.age,
                        age_recorded_on=inquiry.age_recorded_on,
                        issue="Receptionist unavailable; follow up on the inbound inquiry.",
                        urgency="routine",
                        status="pending",
                        reason="receptionist_unavailable",
                    ))

            # A handoff can finish after the first summary was written.
            from app.models.call_summary import CallSummary
            from app.services.inbound.summary_transfer import apply_transfer_status
            summary = db.scalar(select(CallSummary).where(CallSummary.call_id == call_id))
            if summary:
                summary.summary = apply_transfer_status(summary.summary, inquiry.transfer_status)

        return True
    except Exception:
        logger.exception("Could not save receptionist result for call %s", call_id)
        return False
    
# ==================================================
# CALLBACK RECORD
# ==================================================

def ensure_pending_callback(call_id: str, urgency: str = "routine") -> bool:
    """Create or refresh the pending callback from the saved inquiry."""
    if not call_id:
        return False

    try:
        with get_session() as db:
            inquiry = db.scalar(
                select(InboundInquiry)
                .where(InboundInquiry.call_id == call_id)
                .with_for_update()
            )
            if not inquiry:
                logger.error("No inquiry available for callback: %s", call_id)
                return False

            callback = db.scalar(
                select(Callback).where(
                    Callback.call_id == call_id,
                    Callback.status == "pending",
                ).limit(1)
            )

            issue = (
                inquiry.condition
                or inquiry.symptoms
                or "Inbound call: follow up on the caller's inquiry."
            )

            if callback:
                callback.phone = inquiry.phone
                if inquiry.name:
                    callback.name = inquiry.name
                if inquiry.date_of_birth:
                    callback.date_of_birth = inquiry.date_of_birth
                if inquiry.age is not None:
                    callback.age = inquiry.age
                    callback.age_recorded_on = inquiry.age_recorded_on
                callback.issue = issue
                if urgency == "urgent" and callback.urgency == "routine":
                    callback.urgency = "urgent"
            else:
                db.add(Callback(
                    call_id=call_id,
                    caller_id=inquiry.caller_id,
                    phone=inquiry.phone,
                    name=inquiry.name,
                    date_of_birth=inquiry.date_of_birth,
                    age=inquiry.age,
                    age_recorded_on=inquiry.age_recorded_on,
                    issue=issue,
                    urgency=urgency,
                    status="pending",
                    reason="inbound_callback",
                ))

        return True
    except Exception:
        logger.exception("Could not save callback for call %s", call_id)
        return False
