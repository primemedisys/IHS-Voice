"""
Pre-op inbound agent: prompt gating, stage lines, routing, tool shape. Offline: no database, no LLM.
Run: python tests/test_preop_inbound_offline.py
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402

from app.agent import graph  # noqa: E402
from app.agent.identity import nodes as identity_nodes  # noqa: E402
from app.agent.intake import tools as tools_module  # noqa: E402
from app.agent.intake.prompts import build_system_prompt  # noqa: E402
from app.agent.prompts import opd_inbound  # noqa: E402
from app.agent.shared.loader import set_reply_language  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
PLAN = {"procedure_name": "Right knee surgery", "planned_date": "2026-12-20", "surgeon": "Dr P",
        "hospital": "City Hospital", "status": "planned"}
PRE_CTX = {
    "stage": "pre_op", "surgery_plan": PLAN,
    "instructions": [{"text": "PREP-DOC: bring your Aadhaar card and previous reports.", "language": None}],
    "questions": [{"question": "Can I drink water?", "answer": "PREP-QA: Follow the written checklist.", "language": None}],
    "appointment": {"appointment_at": datetime(2035, 12, 17, 19, 0, tzinfo=IST), "stage": "pre_op"},
}
OPD_ONLY = "OPD-SECRET bring old x-rays"
BASE = {"caller_type": "existing", "patient_id": 1, "turn_level": "routine", "approved_phone_match": True}


def _prompt(ctx, verified=True):
    opd_inbound.build_opd_context = lambda patient_id, verified: ctx
    return build_system_prompt({**BASE, "is_verified": verified})


def test_verified_pre_op_prompt_has_the_plan_the_approved_rows_and_the_rules():
    p = _prompt(PRE_CTX)
    assert "PRE-SURGERY INFORMATION" in p and "procedure: Right knee surgery" in p
    assert "planned date: 20 December 2026" in p and "surgeon: Dr P" in p and "hospital: City Hospital" in p
    assert "PREP-DOC" in p and "PREP-QA" in p and "17 December 2035 at 7:00 PM" in p
    assert "note_clinic_question" in p and "medicines" in p and "Never invent" in p
    assert "Do NOT call request_callback" in p and "Never diagnose" in p


def test_pre_op_prompt_never_contains_opd_or_post_op_content():
    p = _prompt({**PRE_CTX, "instructions": [{"text": "PREP-DOC", "language": None}]})
    assert OPD_ONLY not in p and "POST-SURGERY" not in p and "DOCTOR-APPROVED INFORMATION FOR THIS VERIFIED PATIENT" not in p


def test_unverified_pre_op_caller_gets_nothing_private():
    p = _prompt(PRE_CTX, verified=False)
    for secret in ("PREP-DOC", "PREP-QA", "Right knee surgery", "20 December", "City Hospital", "PRE-SURGERY INFORMATION"):
        assert secret not in p, secret
    assert "request_identity_verification" in p and "surgery date" in p


def test_pre_op_without_a_plan_says_so():
    p = _prompt({**PRE_CTX, "surgery_plan": None, "appointment": None})
    assert "Surgery plan: none on record." in p and "Upcoming pre-surgery appointment: none on record." in p


def test_an_empty_pre_op_stage_says_nothing_is_approved():
    p = _prompt({**PRE_CTX, "instructions": [], "questions": []})
    assert "no approved instructions or questions saved for this stage" in p


def test_opd_patients_still_get_the_stage_1_block():
    p = _prompt({"stage": "opd", "instructions": [{"text": OPD_ONLY, "language": None}], "questions": [], "appointment": None})
    assert OPD_ONLY in p and "DOCTOR-APPROVED INFORMATION FOR THIS VERIFIED PATIENT ONLY" in p
    assert "PRE-SURGERY" not in p and "POST-SURGERY" not in p
    p2 = _prompt({"instructions": [{"text": OPD_ONLY, "language": None}], "questions": []})       # no stage key = OPD
    assert OPD_ONLY in p2 and "PRE-SURGERY" not in p2


def test_post_op_block_is_conservative():
    p = _prompt({"stage": "post_op", "surgery_plan": {**PLAN, "actual_date": "2026-12-20", "status": "completed"},
                 "instructions": [{"text": "RECOVERY-DOC: keep the wound dry.", "language": None}], "questions": [], "appointment": None})
    assert "POST-SURGERY INFORMATION" in p and "RECOVERY-DOC" in p and "surgery date: 20 December 2026" in p
    assert "Never say that a symptom is normal" in p and "note_clinic_question" in p
    assert "PRE-SURGERY" not in p


def test_stage_lines_for_a_verified_patient():
    set_reply_language("en")
    identity_nodes.stage_service.resolve_patient_stage = lambda pid: "pre_op"
    identity_nodes.surgery_plans.get_plan = lambda pid: PLAN
    line = identity_nodes._verified_line(1, "Subham")
    assert line == ("Thank you, Subham. Your surgery is planned for 20 December. I can help with the preparation "
                    "information approved by the clinic. What would you like to know?")
    for lang in ("hi", "or"):
        set_reply_language(lang)
        text = identity_nodes._verified_line(1, "Subham")
        assert "Subham" in text and "20 " in text and "December" not in text
    set_reply_language("en")

    identity_nodes.surgery_plans.get_plan = lambda pid: {**PLAN, "planned_date": None}       # no date -> normal line
    assert identity_nodes._verified_line(1, "Subham") is None
    identity_nodes.surgery_plans.get_plan = lambda pid: None
    assert identity_nodes._verified_line(1, "Subham") is None

    identity_nodes.stage_service.resolve_patient_stage = lambda pid: "post_op"
    assert identity_nodes._verified_line(1, "Subham") == "Thank you, Subham. How are you feeling after your surgery?"


def test_opd_patients_keep_the_appointment_line_and_a_stage_lookup_failure_falls_back_to_opd():
    set_reply_language("en")
    when = datetime(2035, 12, 10, 11, 0, tzinfo=IST)
    identity_nodes.patient_context.next_appointment = lambda pid: {"appointment_at": when}
    identity_nodes.stage_service.resolve_patient_stage = lambda pid: "opd"
    assert "You already have an appointment with the doctor on 10 December" in identity_nodes._verified_line(1, "Subham")

    def broken(pid):
        raise RuntimeError("db down")

    identity_nodes.stage_service.resolve_patient_stage = broken
    assert "You already have an appointment" in identity_nodes._verified_line(1, "Subham")


def _turns(n, **extra):
    return {"messages": [AIMessage("a plain reply")], "intake_turns": n, "is_verified": True, "patient_id": 1, **extra}


def test_a_verified_surgical_patient_is_never_pushed_into_a_booking_offer():
    graph.stage_service.resolve_patient_stage = lambda pid: "pre_op"
    assert graph.route_after_assistant(_turns(20)) == graph.END
    graph.stage_service.resolve_patient_stage = lambda pid: "post_op"
    assert graph.route_after_assistant(_turns(20)) == graph.END


def test_everyone_else_keeps_the_stage_1_safety_net():
    graph.stage_service.resolve_patient_stage = lambda pid: "opd"
    assert graph.route_after_assistant(_turns(8)) == "offer_booking"
    assert graph.route_after_assistant(_turns(7)) == graph.END
    graph.stage_service.resolve_patient_stage = lambda pid: "pre_op"
    assert graph.route_after_assistant(_turns(20, is_verified=False)) == "offer_booking"    # unverified
    assert graph.route_after_assistant({**_turns(20), "patient_id": None}) == "offer_booking"   # a new caller

    def broken(pid):
        raise RuntimeError("db down")

    graph.stage_service.resolve_patient_stage = broken
    assert graph.route_after_assistant(_turns(20)) == "offer_booking"                       # unsure -> old behaviour


def test_the_clinic_task_tool_is_registered_and_hides_its_internals():
    assert tools_module.note_clinic_question in tools_module.TOOLS
    schema = tools_module.note_clinic_question.tool_call_schema.model_json_schema()
    assert set(schema["properties"]) == {"question", "urgency"}, schema["properties"]
    assert schema["properties"]["urgency"]["enum"] == ["routine", "urgent"]
    assert [t.name for t in tools_module.TOOLS] == ["request_callback", "request_identity_verification",
                                                    "connect_to_assistant", "note_clinic_question"]


def test_a_verified_surgical_patient_saying_they_are_done_gets_the_goodbye_and_hangup():
    graph.stage_service.resolve_patient_stage = lambda pid: "pre_op"
    for text in ("That's all, thank you.",
                 "ହଁ ବାସ ବାସ ସେତିକି ଥିଲା ଆଉ କିଛି ଦରକାର ନାହିଁ",
                 "बस इतना ही, धन्यवाद",
                 "ok bye"):
        state = {**BASE, "is_verified": True, "messages": [HumanMessage(text)]}
        assert graph.route_after_urgency(state) == "finish_call", text
    question = {**BASE, "is_verified": True, "messages": [HumanMessage("Can I drink water before surgery?")]}
    assert graph.route_after_urgency(question) == "assistant"


def test_the_closing_line_is_the_approved_goodbye_and_the_call_really_ends():
    out = graph.finish_call({**BASE, "is_verified": True})
    assert out["action"] == "end" and out["phase"] == graph.flow.PHASE_DONE
    assert out["messages"][0].content and "Take care" in out["messages"][0].content      # English approved line


def test_a_plain_unverified_caller_must_verify_but_a_phone_matched_or_opd_caller_closes():
    graph.stage_service.resolve_patient_stage = lambda pid: "pre_op"
    plain = {**BASE, "is_verified": False, "approved_phone_match": False,
             "messages": [HumanMessage("that's all")]}
    assert graph.route_after_urgency(plain) != "finish_call"
    matched = {**BASE, "is_verified": False, "approved_phone_match": True,
               "messages": [HumanMessage("that's all")]}
    assert graph.route_after_urgency(matched) == "finish_call"
    graph.stage_service.resolve_patient_stage = lambda pid: "opd"
    opd = {**BASE, "is_verified": True, "messages": [HumanMessage("that's all")]}
    assert graph.route_after_urgency(opd) == "finish_call"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
