"""Conservative fast path for a saved, uncomplicated intake update."""
import re
import logging

from langchain_core.messages import AIMessage, ToolMessage # type: ignore

from app.agent.shared.loader import current_language

logger = logging.getLogger(__name__)
QUESTIONS = {
    "injury_details": {
        "en": "Could you tell me what happened and where you're hurt?",
        "hi": "क्या आप बता सकते हैं कि क्या हुआ और आपको कहाँ चोट लगी है?",
        "or": "କଣ ଘଟିଲା ଏବଂ ଆପଣଙ୍କୁ କେଉଁଠି ଆଘାତ ଲାଗିଛି, କହିପାରିବେ କି?",
    },
    "condition": {
        "en": "What problem or injury are you experiencing?",
        "hi": "आपको क्या समस्या या चोट है?",
        "or": "ଆପଣଙ୍କର କଣ ସମସ୍ୟା ବା ଆଘାତ ହୋଇଛି?",
    },
    "started_when": {
        "en": "When did this start?",
        "hi": "यह कब से शुरू हुआ?",
        "or": "ଏହା କେବେଠାରୁ ଆରମ୍ଭ ହୋଇଛି?",
    },
    "severity": {
        "en": "How severe is it?",
        "hi": "यह कितना गंभीर है?",
        "or": "ଏହା କେତେ ଗୁରୁତର ଅଛି?",
    },
    "prior_treatment": {
        "en": "Have you taken any treatment or medicine for this?",
        "hi": "क्या आपने इसके लिए कोई इलाज या दवा ली है?",
        "or": "ଏଥିପାଇଁ ଆପଣ କିଛି ଚିକିତ୍ସା କିମ୍ବା ଔଷଧ ନେଇଛନ୍ତି କି?",
    },
}

# Fail closed when a caller may be asking for something, correcting, or changing topic.
_UNSAFE = re.compile(
    r"\?|？|\b(?:no|not|never|but|sorry|rather|instead|wrong|correct|change|"
    r"doctor|surgery|operation|assistant|reception|appointment|book|call|"
    r"what|when|where|why|how|can|could|would|please|help|repeat)\b|"
    r"नहीं|नही|नाही|क्या|क्यों|कैसे|कब|कहाँ|कहां|डॉक्टर|सर्जरी|अपॉइंटमेंट|बदल|गलत|लेकिन|माफ|"
    r"କଣ|କିପରି|କେବେ|କେଉଁଠି|ଡାକ୍ତର|ସର୍ଜରୀ|ଅପରେସନ|ଆପଏଣ୍ଟମେଣ୍ଟ|"
    r"ଫୋନ୍|କଲ୍|କିନ୍ତୁ|ଭୁଲ|ସଂଶୋଧନ|ଦୁଃଖିତ|ନାହିଁ|ନାଇଁ|ନୁହେଁ",
    re.IGNORECASE,
)
_DESCRIPTION_QUESTION = re.compile(
    r"what happened|how did (?:it|that|the accident) happen|"
    r"क्या हुआ|कैसे हुआ|କଣ ହେଲା|କଣ ଘଟିଲା|କିପରି ହେଲା",
    re.IGNORECASE,
)
_GENERAL_HELP_QUESTION = re.compile(
    r"how (?:may|can) i help|कैसे मदद|किस तरह.*मदद|କିପରି ସାହାଯ୍ୟ",
    re.IGNORECASE,
)
_ONSET_QUESTION = re.compile(
    r"\bwhen\b.{0,60}\b(?:start|started|happen|happened|occur|occurred)\b|"
    r"कब.{0,40}(?:शुरू|हुआ|हुई)|"
    r"କେବେ.{0,45}(?:ଆରମ୍ଭ|ହେଲା|ହୋଇ|ହେଇ|ଘଟ)",
    re.IGNORECASE,
)
_CLEAR_ONSET_ANSWER = re.compile(
    r"^(?:(?:it\s+)?(?:started|was)\s+)?(?:\d{1,2}|one|two|three|four|five|six|seven)\s+"
    r"(?:days?|weeks?|months?|years?)\s+ago[.!]?$|"
    r"^(?:(?:ହେଇଗଲାଣି|ଏଇଟା)\s+)?\d{1,2}\s*(?:ଦିନ|ସପ୍ତାହ|ମାସ|ବର୍ଷ)\s*"
    r"(?:ତଳେ|ଆଗରୁ)(?:\s+ହେଇଥିଲା)?[.!।]?$",
    re.IGNORECASE,
)


def fast_question_field(state: dict, *, log_reason: bool = False) -> str | None:
    """Only trust a successful routine save with an explicit safe-path signal."""
    def skip(reason: str) -> None:
        if log_reason:
            logger.info("[Intake] fast path skipped: %s", reason)
        return None

    def accepted(field: str) -> str:
        if log_reason:
            logger.info("[Intake] fast path: saved record verified, next field=%s", field)
        return field

    messages = state.get("messages") or []
    if len(messages) < 2 or not isinstance(messages[-1], ToolMessage):
        return skip("missing tool result")
    result, request = messages[-1], messages[-2]
    if not isinstance(request, AIMessage) or getattr(result, "name", "") != "request_callback":
        return skip("unexpected tool result")
    calls = getattr(request, "tool_calls", None) or []
    if len(calls) != 1 or calls[0].get("name") != "request_callback":
        return skip("multiple or different tools")
    if calls[0].get("id") != getattr(result, "tool_call_id", None):
        return skip("tool result mismatch")
    args = calls[0].get("args") or {}
    simple = args.get("simple_intake_update")
    suggested = args.get("next_intake_field")
    text = next((str(m.content) for m in reversed(messages) if getattr(m, "type", "") == "human"), "")
    prior = [m for m in messages[:-2] if isinstance(m, AIMessage) and not getattr(m, "tool_calls", None)]
    last_question = str(prior[-1].content or "") if prior else ""
    # An explicit false always wins. A suggested field can opt in only when
    # the separate flag was omitted, never when the model rejected the fast path.
    opted_in = simple is True or (simple is None and suggested in QUESTIONS)
    # Some models omit both optional signals for an unambiguous duration answer.
    # Only recover this very narrow case, never an explicit false or a correction.
    if (not opted_in and simple is None and suggested is None
            and isinstance(args.get("started_when"), str) and args["started_when"].strip()
            and _ONSET_QUESTION.search(last_question) and _CLEAR_ONSET_ANSWER.fullmatch(text.strip())):
        opted_in = True
    if args.get("urgency") != "routine":
        return skip("tool urgency is not routine")
    if not opted_in:
        return skip("model explicitly declined fast path" if simple is False
                    else "no safe fast-path signal")
    if args.get("wants_appointment") is not None or state.get("urgency") not in (None, "routine"):
        return skip("appointment or urgent context")
    if getattr(result, "status", "success") != "success":
        return skip("tool failed")
    if not text.strip() or _UNSAFE.search(text):
        return skip("possible question, correction or request")
    if re.search(r"\bactually\b", text, re.IGNORECASE):
        initial_accident = (
            state.get("intake_turns") == 1
            and args.get("injury_details_needed") is True
            and _GENERAL_HELP_QUESTION.search(last_question)
        )
        if not initial_accident and not _DESCRIPTION_QUESTION.search(last_question):
            return skip("ambiguous actually")
    prefix = "Saved. Intake still missing: "
    content = str(result.content)
    if content == "Saved. Injury details missing: ask what happened and where they are hurt.":
        if args.get("injury_details_needed") is not True:
            return skip("missing detail flag")
        if suggested is not None and suggested != "injury_details":
            return skip("suggestion disagrees with saved record")
        return accepted("injury_details")
    if not content.startswith(prefix) or not content.endswith("."):
        return skip("save incomplete or unrecognized")
    missing = content[len(prefix):-1].split(", ")
    if not missing or any(field not in QUESTIONS for field in missing):
        return skip("unknown intake field")
    if suggested is not None and suggested != missing[0]:
        return skip("suggestion disagrees with saved record")
    return accepted(missing[0])


def ask_missing_intake(state: dict) -> dict:
    field = fast_question_field(state)
    if field is None:
        raise ValueError("Fast intake question called without a safe saved update")
    variants = QUESTIONS[field]
    return {"messages": [AIMessage(variants.get(current_language(), variants["en"]))]}
