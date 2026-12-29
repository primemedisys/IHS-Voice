"""Quick, model-free parsers for spoken age and yes/no confirmations."""

import re

_CONFIRM_YES = {
    "ହଁ", "ଆଜ୍ଞା", "ହୋ", "ଠିକ୍", "ଠିକ", "ହଉ", "ଜି",
    "yes", "yess", "yeah", "yeha", "yep", "yup", "ok", "okay", "okk", "sure", "correct",
    "haan", "han", "hnn", "haa", "ji", "bilkul", "thik", "theek",
    "हाँ", "हां", "जी", "ठीक", "बिल्कुल", "बिलकुल", "सही", "ਬਿਲਕੁਲ",
}
_CONFIRM_NO = {
    "ନା", "ନାହିଁ", "ନାଇଁ", "ନୁହେଁ", "ନାଁ",
    "no", "nope", "nah", "naa", "na", "nuh", "nahi", "nahin",
    "नहीं", "नही", "नाही", "ना",
}
_CONFIRM_FILLER = {"hmm", "hm", "um", "uh", "ଆଁ", "हम्म", "ह्म्म"}
_CONFIRM_PHRASES_YES = {
    "ହଁ ଠିକ୍ ଅଛି", "ହଁ ଠିକ ଅଛି", "ଠିକ୍ ଅଛି", "ଠିକ ଅଛି",
    "ହଁ ବିଲକୁଲ", "ହଁ ବିଲ୍କୁଲ",
}

_AGE_RE = re.compile(
    r"^(?:ଆଉ\s+)?(?:(?:i am|i'm|im|my age is|age is|meri umar|meri umr|मेरी उम्र|"
    r"ମୋ ବୟସ ହେଲା|ମୋ ବୟସ|ମୋ age ହେଲା|ମୋର age ନା|"
    r"amar age hela|ମୋତେ|ମତେ)\s+)?"
    r"(\d{1,3})(?:\s*(?:years?|yrs?|year old|years old|साल|वर्ष|ବର୍ଷ))?(?:\s*old)?$"
)


def quick_confirmation(text: str) -> str:
    """Recognize only complete responses made of yes/no/filler words.

    A bare hum is ambiguous. Any other words (including corrections) go through
    identity extraction rather than being accepted merely because they start "yes".
    """
    reply = re.sub(r"[?!.।。,;]+", " ", (text or "").casefold())
    if " ".join(reply.split()) in _CONFIRM_PHRASES_YES:
        return "yes"
    tokens = reply.split()
    if not tokens or any(word not in _CONFIRM_YES | _CONFIRM_NO | _CONFIRM_FILLER for word in tokens):
        return "unclear"
    if any(word in _CONFIRM_NO for word in tokens):
        return "no"
    return "yes" if any(word in _CONFIRM_YES for word in tokens) else "unclear"


def ambiguous_confirmation_sound(text: str) -> bool:
    """A bare hum/filler does not establish identity confirmation."""
    reply = re.sub(r"[?!.।。,;]+", " ", (text or "").casefold())
    tokens = reply.split()
    return bool(tokens) and all(word in _CONFIRM_FILLER for word in tokens)


def quick_age(text: str) -> int | None:
    """Plain age answers ('22', 'I am 22', '22 years') never need the LLM."""
    reply = " ".join((text or "").casefold().strip().strip("?.!,। ").split())
    match = _AGE_RE.fullmatch(reply)
    if not match:
        return None
    age = int(match.group(1))
    return age if 0 <= age <= 120 else None
