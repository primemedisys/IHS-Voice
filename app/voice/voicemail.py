"""Conservative voicemail greeting detection; uncertain speech is not classified."""

import re


def likely_voicemail(text: str) -> bool:
    """Recognize explicit voicemail/recorded-message greetings, not ordinary speech."""
    normalized = re.sub(r"\s+", " ", (text or "").casefold()).strip()
    if not normalized:
        return False
    explicit = (
        "your call has been forwarded to voicemail",
        "your call has been forwarded to voice mail",
        "please leave a message after the tone",
        "please leave a message after the beep",
        "please record your message after the tone",
        "please record your message after the beep",
        "you have reached the voicemail",
        "you've reached the voicemail",
        "you have reached the voice mailbox",
        "आपका कॉल वॉइसमेल",
        "बीप के बाद अपना संदेश रिकॉर्ड करें",
        "ବିପ୍ ପରେ ଆପଣଙ୍କ ବାର୍ତ୍ତା ରେକର୍ଡ କରନ୍ତୁ",
    )
    if any(phrase in normalized for phrase in explicit):
        return True
    standalone = normalized.rstrip(" .!?")
    if standalone in ("please leave a message", "please leave your message"):
        return True
    return ("please leave a message" in normalized
            and ("not available" in normalized or "unable to answer" in normalized))
