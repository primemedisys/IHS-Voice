"""
Post-op inbound agent: prompt gating, stage lines, routing, closing. Offline: no database, no LLM.
Run: python tests/test_postop_inbound_offline.py
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402

from app.agent import graph  # noqa: E402
from app.agent.identity import nodes as identity_nodes  # noqa: E402
from app.agent.intake.prompts import build_system_prompt  # noqa: E402
from app.agent.prompts import opd_inbound  # noqa: E402
from app.agent.shared.loader import set_reply_language  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
PLAN = {"procedure_name": "Right knee surgery", "planned_date": "2026-12-10",
        "actual_date": "2026-12-12", "surgeon": "Dr P", "hospital": "City Hospital",
        "status": "completed"}
POST_CTX = {
    "stage": "post_op", "surgery_plan": PLAN,
    "instructions": [{"text": "RECOVERY-DOC: keep the wound dry and clean.", "language": None}],
    "questions": [{"question": "When can I walk?", "answer": "RECOVERY-QA: Follow the physiotherapy plan.",
                   "language": None}],
    "appointment": {"appointment_at": datetime(2035, 12, 20, 19, 0, tzinfo=IST), "stage": "post_op"},
}
OPD_ONLY = "OPD-SECRET bring old x-rays"
BASE = {"caller_type": "existing", "patient_id": 1, "turn_level": "routine", "approved_phone_match": True}


def _prompt(ctx, verified=True):
    opd_inbound.build_opd_context = lambda patient_id, verified: ctx
    return build_system_prompt({**BASE, "is_verified": verified})


def test_verified_post_op_prompt_has_the_plan_the_approved_rows_and_the_rules():
    p = _prompt(POST_CTX)
    assert "POST-SURGERY INFORMATION" in p and "procedure: Right knee surgery" in p
    assert "surgery date: 12 December 2026" in p and "surgeon: Dr P" in p and "hospital: City Hospital" in p
    assert "RECOVERY-DOC" in p and "RECOVERY-QA" in p and "20 December 2035 at 7:00 PM" in p
    assert "note_clinic_question" in p and "Never say that a symptom is normal" in p
    assert "Do NOT call request_callback" in p and "Never diagnose" in p
    assert "urgency='urgent'" in p and "fever" in p and "heavy bleeding" in p and "chest pain" in p


def test_post_op_prompt_never_contains_opd_or_pre_op_content():
    p = _prompt({**POST_CTX, "instructions": [{"text": "RECOVERY-DOC", "language": None}]})
    assert OPD_ONLY not in p and "PRE-SURGERY" not in p
    assert "DOCTOR-APPROVED INFORMATION FOR THIS VERIFIED PATIENT" not in p


def test_unverified_post_op_caller_gets_nothing_private():
    p = _prompt(POST_CTX, verified=False)
    for secret in ("RECOVERY-DOC", "RECOVERY-QA", "Right knee surgery", "12 December", "City Hospital",
                   "POST-SURGERY INFORMATION"):
        assert secret not in p, secret
    assert "request_identity_verification" in p and "recovery" in p


def test_post_op_without_a_plan_or_follow_up_says_so():
    p = _prompt({**POST_CTX, "surgery_plan": None, "appointment": None})
    assert "Surgery plan: none on record." in p and "Upcoming follow-up appointment: none on record." in p


def test_an_empty_post_op_stage_says_nothing_is_approved():
    p = _prompt({**POST_CTX, "instructions": [], "questions": []})
    assert "no approved instructions or questions saved for this stage" in p


def test_opd_patients_still_get_the_stage_1_block():
    p = _prompt({"stage": "opd", "instructions": [{"text": OPD_ONLY, "language": None}], "questions": [],
                 "appointment": None})
    assert OPD_ONLY in p and "DOCTOR-APPROVED INFORMATION FOR THIS VERIFIED PATIENT ONLY" in p
    assert "PRE-SURGERY" not in p and "POST-SURGERY" not in p


def test_stage_line_for_a_verified_post_op_patient():
    set_reply_language("en")
    identity_nodes.stage_service.resolve_patient_stage = lambda pid: "post_op"
    identity_nodes.surgery_plans.get_plan = lambda pid: PLAN
    line = identity_nodes._verified_line(1, "Subham")
    assert line == "Thank you, Subham. Your surgery was on 12 December. How are you feeling now?"
    for lang in ("hi", "or"):
        set_reply_language(lang)
        text = identity_nodes._verified_line(1, "Subham")
        assert "Subham" in text and "12 " in text and "December" not in text
    set_reply_language("en")

    identity_nodes.surgery_plans.get_plan = lambda pid: {**PLAN, "actual_date": None}      # planned date fallback
    assert "on 10 December" in identity_nodes._verified_line(1, "Subham")
    identity_nodes.surgery_plans.get_plan = lambda pid: {**PLAN, "actual_date": None, "planned_date": None}
    assert identity_nodes._verified_line(1, "Subham") == "Thank you, Subham. How are you feeling after your surgery?"

    def broken(pid):
        raise RuntimeError("db down")

    identity_nodes.surgery_plans.get_plan = broken
    assert identity_nodes._verified_line(1, "Subham") is None                              # generic line, no crash


def _turns(n, **extra):
    return {"messages": [AIMessage("a plain reply")], "intake_turns": n, "is_verified": True, "patient_id": 1, **extra}


def test_a_verified_post_op_patient_is_never_pushed_into_a_booking_offer():
    graph.stage_service.resolve_patient_stage = lambda pid: "post_op"
    assert graph.route_after_assistant(_turns(20)) == graph.END


def test_a_verified_post_op_patient_saying_they_are_done_gets_the_goodbye_and_hangup():
    graph.stage_service.resolve_patient_stage = lambda pid: "post_op"
    for text in ("That's all, thank you.",
                 "ଆଉ କିଛି ଦରକାର ନାହିଁ",
                 "बस इतना ही, धन्यवाद",
                 "ok bye"):
        state = {**BASE, "is_verified": True, "messages": [HumanMessage(text)]}
        assert graph.route_after_urgency(state) == "finish_call", text
    question = {**BASE, "is_verified": True, "messages": [HumanMessage("Is my wound healing well?")]}
    assert graph.route_after_urgency(question) == "assistant"


def test_a_plain_unverified_post_op_caller_must_verify_first_not_close():
    graph.stage_service.resolve_patient_stage = lambda pid: "post_op"
    state = {**BASE, "is_verified": False, "approved_phone_match": False,
             "messages": [HumanMessage("that's all")]}
    assert graph.route_after_urgency(state) != "finish_call"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
