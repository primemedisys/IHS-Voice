"""Offline checks: private data is gated behind verification. Run: python tests/test_opd_inbound_offline.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import graph  # noqa: E402
from app.agent.intake.prompts import build_system_prompt  # noqa: E402
from app.agent.prompts import opd_inbound  # noqa: E402

SECRET = "Bring old X-ray SECRET123"


def _fake_ctx(patient_id, verified):
    return {"instructions": [{"text": SECRET, "language": None}],
            "questions": [{"question": "Can I eat?", "answer": "Light meal OK", "language": None}]}


opd_inbound.build_opd_context = _fake_ctx

BASE = {"caller_type": "existing", "patient_id": 1, "turn_level": "routine"}


def test_unverified_phone_match_hides_private_data():
    p = build_system_prompt({**BASE, "approved_phone_match": True, "is_verified": False})
    assert SECRET not in p and "request_identity_verification" in p


def test_unverified_existing_hides_private_data():
    assert SECRET not in build_system_prompt({**BASE, "is_verified": False})


def test_verified_gets_private_data():
    p = build_system_prompt({**BASE, "approved_phone_match": True, "is_verified": True})
    assert SECRET in p and "Light meal OK" in p


def test_new_caller_never_gets_private_data():
    assert SECRET not in build_system_prompt({"caller_type": "new", "patient_id": 1, "is_verified": False})


def test_routing_phone_match():
    s = {**BASE, "approved_phone_match": True, "is_verified": False}
    assert graph.route_after_urgency(s) == "assistant"
    assert graph.route_after_urgency({**s, "verify_requested": True}) == "verify_existing_identity"
    assert graph.route_after_urgency({**s, "verify_requested": True, "verify_attempts": 2}) == "assistant"


def test_routing_plain_existing_still_verifies():
    s = {**BASE, "approved_phone_match": False, "is_verified": False}
    assert graph.route_after_urgency(s) == "verify_existing_identity"
    assert graph.route_after_urgency({**s, "verify_attempts": 2}) == "verification_locked"


def test_emergency_first():
    assert graph.route_after_urgency({**BASE, "turn_level": "emergency"}) == "escalate"



# ????????????? existing patient: appointment + connect to the assistant ?????????????

from datetime import datetime, timedelta, timezone  # noqa: E402

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage  # noqa: E402

from app.agent.identity import nodes as identity_nodes  # noqa: E402
from app.agent.shared.loader import set_reply_language  # noqa: E402

_IST = timezone(timedelta(hours=5, minutes=30))
_WHEN = datetime(2035, 12, 10, 11, 0, tzinfo=_IST)


def _ctx_with(appointment):
    return lambda patient_id, verified: {
        "instructions": [{"text": SECRET, "language": None}], "questions": [], "appointment": appointment}


def test_verified_prompt_has_the_appointment_and_the_connect_rule():
    opd_inbound.build_opd_context = _ctx_with({"appointment_at": _WHEN})
    p = build_system_prompt({**BASE, "approved_phone_match": True, "is_verified": True})
    assert "10 December 2035 at 11:00 AM" in p and "connect_to_assistant" in p


def test_unverified_prompt_never_has_the_appointment():
    opd_inbound.build_opd_context = _ctx_with({"appointment_at": _WHEN})
    p = build_system_prompt({**BASE, "approved_phone_match": True, "is_verified": False})
    assert "11:00 AM" not in p and "December 2035" not in p


def test_verified_prompt_without_an_appointment_says_none_on_record():
    opd_inbound.build_opd_context = _ctx_with(None)
    p = build_system_prompt({**BASE, "approved_phone_match": True, "is_verified": True})
    assert "none on record" in p


def test_after_verification_the_agent_says_the_appointment_in_each_language():
    identity_nodes.patient_context.next_appointment = lambda pid: {"appointment_at": _WHEN}
    set_reply_language("en")
    line = identity_nodes._appointment_line(1, "Subham")
    assert line == ("Thank you, Subham. You already have an appointment with the doctor on 10 December at "
                    "11:00 AM. Do you have any question? I can also connect you to our assistant.")
    for lang in ("hi", "or"):
        set_reply_language(lang)
        text = identity_nodes._appointment_line(1, "Subham")
        assert "Subham" in text and "11:00 AM" in text and "10 " in text and "December" not in text
    set_reply_language("en")


def test_no_appointment_means_the_normal_verified_line():
    identity_nodes.patient_context.next_appointment = lambda pid: None
    assert identity_nodes._appointment_line(1, "Subham") is None


def test_a_lookup_problem_does_not_claim_no_appointment():
    def boom(pid):
        raise RuntimeError("db down")
    identity_nodes.patient_context.next_appointment = boom
    assert "cannot check" in identity_nodes._appointment_line(1, "Subham").lower()


def test_the_transfer_needs_both_the_models_flag_and_a_real_request_from_the_caller():
    from app.agent.intake import tools as tools_module
    state = {"messages": [HumanMessage("When is my appointment?")]}
    real = tools_module._caller_wants_assistant
    try:
        tools_module._caller_wants_assistant = lambda messages: True
        agreed = tools_module.connect_to_assistant.invoke({"caller_agreed": True, "state": state})
        assert agreed.startswith("Connecting")
        # the model says "agreed" but the caller only asked a question -> nobody is transferred
        tools_module._caller_wants_assistant = lambda messages: False
        refused = tools_module.connect_to_assistant.invoke({"caller_agreed": True, "state": state})
        # the model itself says it is only offering
        tools_module._caller_wants_assistant = lambda messages: True
        offered = tools_module.connect_to_assistant.invoke({"caller_agreed": False, "state": state})
    finally:
        tools_module._caller_wants_assistant = real
    assert refused.startswith("NOT connected") and offered.startswith("NOT connected")
    go = {"messages": [AIMessage("ok"), ToolMessage(content=agreed, name="connect_to_assistant", tool_call_id="1")]}
    wait = {"messages": [AIMessage("ok"), ToolMessage(content=refused, name="connect_to_assistant", tool_call_id="2")]}
    assert graph.route_after_tools(go) == "connect_assistant"
    assert graph.route_after_tools(wait) == "assistant"        # the agent just asks; nothing is transferred


def test_the_transfer_check_says_no_when_unsure():
    from app.agent.intake import tools as tools_module
    assert tools_module._caller_wants_assistant([]) is False                      # no caller message at all
    real = tools_module.get_llm
    try:
        def broken():
            raise RuntimeError("llm down")
        tools_module.get_llm = broken
        assert tools_module._caller_wants_assistant([HumanMessage("yes please")]) is False   # error -> no transfer
    finally:
        tools_module.get_llm = real


def test_connect_assistant_transfers_when_open_and_takes_a_callback_slot_when_closed():
    set_reply_language("en")
    graph.flow.is_open_now = lambda now=None: True
    r = graph.connect_assistant({})
    assert r["action"] == "receptionist" and r["phase"] == graph.flow.PHASE_TRANSFERRING
    graph.flow.is_open_now = lambda now=None: False
    r = graph.connect_assistant({})
    assert "action" not in r and r["phase"] == graph.flow.PHASE_SLOT


# ───────────── age verification (name + age, never DOB) ─────────────

from contextlib import contextmanager  # noqa: E402
from datetime import date  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from app.agent.identity.lookup import IdentityTurn  # noqa: E402
from app.services.shared import patients as patient_service  # noqa: E402

_REAL_EXTRACT = identity_nodes.extract_identity_turn
_REAL_SESSION = identity_nodes.get_session
_REAL_VERIFIED_LINE = identity_nodes._verified_line


class _FakeDB:
    def __init__(self, patient):
        self.patient = patient

    def get(self, model, pk):
        return self.patient


@contextmanager
def _fake_session(patient):
    yield _FakeDB(patient)


def _age_setup(patient=None, name_from_text=True):
    set_reply_language("en")
    identity_nodes._verified_line = lambda pid, first: None
    identity_nodes.get_session = lambda: _fake_session(patient)
    identity_nodes.extract_identity_turn = (
        (lambda text, stage: IdentityTurn(full_name=text)) if name_from_text
        else (lambda text, stage: IdentityTurn())
    )


def _run_identity(node, text, stage, **extra):
    state = {"messages": [HumanMessage(text)], "identity_stage": stage, "patient_id": 1, **extra}
    return node(state)


def test_new_greeting_is_exact_and_never_mentions_recording_or_dob():
    from app.agent.shared.loader import pick_reply
    set_reply_language("en")
    assert pick_reply("greeting") == (
        "Hello, welcome to Dr. Pushpak Samal's clinic. I'm the clinic assistant. "
        "May I have your name, please?")
    assert "record" not in pick_reply("greeting").lower()
    replies = __import__("json").loads(
        (Path(__file__).resolve().parents[1] / "data" / "fixed_replies.json").read_text(encoding="utf-8"))
    for key in ("greeting", "new_ask_age", "verify_ask_age", "confirm_age", "ask_how_help", "age_retry"):
        assert set(replies[key]) >= {"en", "hi", "or"}, key
    for old in ("verify_ask_dob", "new_ask_dob", "ask_dob"):
        assert old not in replies


def test_new_caller_confirms_identity_then_provides_location():
    _age_setup()
    try:
        r = _run_identity(identity_nodes.collect_new_identity, "Ramesh Kumar", "new_name")
        assert r["identity_stage"] == "new_age" and r["given_name"] == "Ramesh Kumar"
        assert r["messages"][0].content == "Thank you. Could you please tell me your age?"
        r = _run_identity(identity_nodes.collect_new_identity, "22", r["identity_stage"],
                          given_name=r["given_name"])
        assert r["identity_stage"] == "new_confirm_age" and r["given_age"] == 22
        assert r["messages"][0].content == "Your name is Ramesh Kumar and you are 22 years old, right?"
        assert r["messages"][0].content.lower().count("birth") == 0
        r = _run_identity(identity_nodes.collect_new_identity, "yes", r["identity_stage"],
                          given_name=r["given_name"], given_age=r["given_age"])
        assert r["identity_stage"] == "new_location" and r["identity_status"] == "not_required"
        assert r["patient_name"] == "Ramesh Kumar" and r["given_age"] == 22
        assert r["age_recorded_on"] == date.today().isoformat()
        assert r["messages"][0].content == "Where are you calling from?"
        from unittest.mock import patch
        from app.agent.identity.lookup import LocationTurn
        with patch.object(identity_nodes, "extract_location_turn", return_value=LocationTurn(location="Nayapali")):
            r = _run_identity(identity_nodes.collect_new_identity, "Nayapali", "new_location")
        assert r["identity_stage"] == "complete" and r["location"] == "Nayapali"
        assert r["messages"][0].content == "How may I help you today?"
    finally:
        identity_nodes.extract_identity_turn = _REAL_EXTRACT
        identity_nodes.get_session = _REAL_SESSION
        identity_nodes._verified_line = _REAL_VERIFIED_LINE


def test_new_caller_saying_no_to_age_read_back_is_asked_again():
    _age_setup()
    try:
        r = _run_identity(identity_nodes.collect_new_identity, "no", "new_confirm_age",
                          given_name="Ramesh Kumar", given_age=22)
        assert r["identity_stage"] == "new_confirm_age" and r["messages"][0].content == (
            "What is your correct full name or age?")
    finally:
        identity_nodes.extract_identity_turn = _REAL_EXTRACT


def test_existing_patient_with_only_dob_is_verified_by_name_and_age_within_one_year():
    dob_only = SimpleNamespace(full_name="Ramesh Kumar", date_of_birth=date(2004, 12, 5),
                               age=None, age_recorded_on=None)
    today = date.today()
    expected = patient_service.age_from_dob(dob_only.date_of_birth, today)
    for delta in (-1, 0, 1):
        _age_setup(dob_only)
        try:
            r = _run_identity(identity_nodes.verify_existing_identity, "yes", "confirm_name")
            assert r["identity_stage"] == "verify_name" and r["messages"][0].content == (
                "For verification, could you please tell me your full name?")
            r = _run_identity(identity_nodes.verify_existing_identity, "Ramesh Kumar", r["identity_stage"])
            assert r["identity_stage"] == "verify_age" and r["messages"][0].content == (
                "Thank you. Could you also tell me your age?")
            r = _run_identity(identity_nodes.verify_existing_identity, str(expected + delta), r["identity_stage"],
                              given_name="Ramesh Kumar")
            assert r["identity_stage"] == "verify_confirm_age"
            assert r["messages"][0].content == f"You are {expected + delta} years old, correct?"
            r = _run_identity(identity_nodes.verify_existing_identity, "yes", r["identity_stage"],
                              given_name="Ramesh Kumar", given_age=expected + delta)
            assert r["is_verified"] is True and r["identity_status"] == "verified"
            assert "Ramesh" in r["messages"][0].content
        finally:
            identity_nodes.extract_identity_turn = _REAL_EXTRACT
            identity_nodes.get_session = _REAL_SESSION
            identity_nodes._verified_line = _REAL_VERIFIED_LINE


def test_existing_patient_age_recorded_without_dob_uses_effective_age():
    approx = SimpleNamespace(full_name="Ramesh Kumar", date_of_birth=None,
                             age=30, age_recorded_on=date(2025, 1, 1))
    expected = patient_service.effective_age(approx, date(2026, 12, 23))
    assert expected == 31
    assert patient_service.verify(approx, "Ramesh Kumar", 31)
    assert patient_service.verify(approx, "Ramesh Kumar", 30)       # ±1
    assert not patient_service.verify(approx, "Ramesh Kumar", 29)


def test_two_age_mismatches_lock_verification_with_no_private_details():
    dob_only = SimpleNamespace(full_name="Ramesh Kumar", date_of_birth=date(2004, 12, 5),
                               age=None, age_recorded_on=None)
    expected = patient_service.age_from_dob(dob_only.date_of_birth, date.today())
    _age_setup(dob_only)
    try:
        r = _run_identity(identity_nodes.verify_existing_identity, "yes", "confirm_name")
        r = _run_identity(identity_nodes.verify_existing_identity, "Ramesh Kumar", "verify_name",
                          name_confirmed=True, given_name="Ramesh Kumar")
        r = _run_identity(identity_nodes.verify_existing_identity, str(expected + 5), "verify_age",
                          given_name="Ramesh Kumar")
        r = _run_identity(identity_nodes.verify_existing_identity, "yes", "verify_confirm_age",
                          given_name="Ramesh Kumar", given_age=expected + 5)
        assert r["identity_status"] == "pending" and r["verify_attempts"] == 1
        assert r["identity_stage"] == "verify_name" and "date of birth" not in r["messages"][0].content.lower()
        assert "name and age" in r["messages"][0].content.lower()
        r = _run_identity(identity_nodes.verify_existing_identity, "Ramesh Kumar", "verify_name",
                          name_confirmed=True, verify_attempts=1)
        r = _run_identity(identity_nodes.verify_existing_identity, str(expected - 5), "verify_age",
                          given_name="Ramesh Kumar", verify_attempts=1)
        r = _run_identity(identity_nodes.verify_existing_identity, "yes", "verify_confirm_age",
                          given_name="Ramesh Kumar", given_age=expected - 5, verify_attempts=1)
        assert r["identity_status"] == "failed" and r["verify_attempts"] == 2
        assert "is_verified" not in r
        text = r["messages"][0].content.lower()
        assert "date of birth" not in text and "recorded_on" not in text
    finally:
        identity_nodes.extract_identity_turn = _REAL_EXTRACT
        identity_nodes.get_session = _REAL_SESSION
        identity_nodes._verified_line = _REAL_VERIFIED_LINE


def test_patient_service_age_helpers():
    dob = date(2004, 12, 5)
    assert patient_service.age_from_dob(dob, date(2026, 12, 4)) == 21
    assert patient_service.age_from_dob(dob, date(2026, 12, 5)) == 22
    p = SimpleNamespace(full_name="A B", date_of_birth=dob, age=None, age_recorded_on=None)
    assert patient_service.effective_age(p, date(2026, 12, 23)) == 22
    patient_service.sync_age_from_dob(p, date(2026, 12, 23))
    assert p.age == 22 and p.age_recorded_on == date(2026, 12, 23)
    q = SimpleNamespace(full_name="A B", date_of_birth=None, age=None, age_recorded_on=None)
    patient_service.capture_age(q, 40, date(2026, 12, 23))
    assert q.age == 40 and q.date_of_birth is None
    assert patient_service.verify(q, "A B", 41) and not patient_service.verify(q, "A B", 42)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
