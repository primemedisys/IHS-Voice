"""Deterministic receptionist-connection status for generated summaries."""
import re

_FOOTER = re.compile(r"\nAssistant connection: [^\n]*\s*$")
_CLAIM = re.compile(
    r"\b(?:the\s+)?(?:call|caller|patient|he|she|they)\s+"
    r"(?:(?:was|were|is|got)\s+)?(?:not\s+)?(?:successfully\s+)?(?:connected|transferred)"
    r"(?:\s+(?:to|with)\s+(?:the\s+)?(?:doctor[’']s\s+)?"
    r"(?:assistant|receptionist))?"
    r"|\b(?:the\s+)?(?:caller|patient|he|she|they)\s+"
    r"(?:spoke|talked)\s+(?:to|with)\s+(?:the\s+)?"
    r"(?:doctor[’']s\s+)?(?:assistant|receptionist)",
    re.IGNORECASE,
)


def apply_transfer_status(summary: str, status: str | None) -> str:
    """Replace model-made connection claims with documented provider status."""
    text = _FOOTER.sub("", summary or "").strip()
    text = _CLAIM.sub("assistant connection status is recorded below", text)
    if status == "connected":
        line = "Connected (reported by provider)."
    elif status == "failed":
        line = "Transfer attempted; connection not confirmed."
    elif status == "not_started":
        line = "Transfer did not start."
    elif status in ("requested", "unknown"):
        line = "Transfer requested; outcome not yet confirmed."
    elif status == "none":
        line = "No transfer recorded."
    else:
        line = "Status unavailable or unconfirmed."
    return f"{text}\nAssistant connection: {line}"
