"""Conservative recognition of standalone end-of-call statements."""
import re

_END_PHRASES = (
    "that's all", "thats all", "that is all", "nothing else", "nothing more",
    "no more questions", "i'm done", "im done", "i am done", "bye", "goodbye", "good bye",
    "बस इतना ही", "बस इतना", "और कुछ नहीं", "कुछ नहीं चाहिए", "अब कुछ नहीं",
    "और कोई सवाल नहीं", "अलविदा",
    "ଆଉ କିଛି ନାହିଁ", "ଆଉ କିଛି ନାଇଁ", "ଆଉ କିଛି ଦରକାର ନାହିଁ",
    "ଦରକାର ନାହିଁ", "ବସ୍ ସେତିକି", "ବାସ୍ ସେତିକି", "ବାସ ସେତିକି",
    "ସେତିକି ଥିଲା", "ଏତିକି ଥିଲା", "ଆଉ ପ୍ରଶ୍ନ ନାହିଁ", "କିଛି ପଚାରିବାର ନାହିଁ",
    "ବିଦାୟ", "\u0a2c\u0a38 \u0a20\u0a40\u0a15 \u0a32\u0a3e",
)
_END_WORDS = set(" ".join(_END_PHRASES).split()) | {
    "yes", "no", "ok", "okay", "well", "oh", "ah", "thank", "thanks", "you",
    "ହଁ", "ନା", "ନାଇଁ", "ନାହିଁ", "ବସ", "ବସ୍", "ବାସ", "ବାସ୍", "ମୁଁ", "ମତେ",
    "ଧନ୍ୟବାଦ", "हाँ", "हां", "नहीं", "नही", "बस", "धन्यवाद",
    "\u0a28\u0a39\u0a40\u0a02", "\u0a39\u0a3e\u0a02", "\u0a27\u0a70\u0a28\u0a35\u0a3e\u0a26",
}


def is_standalone_closing(text: str) -> bool:
    """Recognize closing-only wording; mixed details or questions are not endings."""
    if "?" in (text or "") or "？" in (text or ""):
        return False
    clean = re.sub(r"[.,!।;:]+", " ", (text or "").casefold().replace("’", "'"))
    clean = " ".join(clean.split())
    if not clean or not all(word in _END_WORDS for word in clean.split()):
        return False
    padded = f" {clean} "
    return any(f" {phrase} " in padded for phrase in _END_PHRASES)
