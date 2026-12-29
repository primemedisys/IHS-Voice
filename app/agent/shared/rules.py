"""
app/agent/shared/rules.py
──────────────────
Emergency detection in plain Python with NO LLM, so it is predictable and testable.
Phrases come from data/emergency_rules.json (approved by the doctor).
"""

import re
import unicodedata

from app.agent.shared.loader import load_rules


def _norm(text: str) -> str:
    """Preserve Unicode letters, numbers and combining marks in configured phrases."""
    text = unicodedata.normalize("NFC", text.casefold()).replace("'", "").replace("’", "")
    text = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text)
    return re.sub(r"\s+", " ", text).strip()


def classify(text: str) -> str:
    """Return 'emergency', 'urgent' or 'routine' for one caller message (emergency is checked first)."""
    cleaned = _norm(text)
    if not cleaned:
        return "routine"
    padded = f" {cleaned} "
    rules = load_rules()
    for level in ("emergency", "urgent"):
        for phrase in rules.get(level, []):
            normalized = _norm(phrase)
            # Compare whole space-separated phrases; skip punctuation-only rules.
            # Python's \b does not treat Indic combining marks as part of words.
            if normalized and f" {normalized} " in padded:
                return level
    return "routine"
