"""Conservative handling for clearly public, single-purpose clinic questions."""
import re

_ADDRESS_ONLY = (
    re.compile(
        r"^(?:what(?:'s| is)|where is)\s+(?:the\s+)?clinic(?:'s)?\s+address\s*[?.!]*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:ହଁ\s*,?\s*)?(?:ମତେ|ମୋତେ)\s+(?:ଟିକେ\s+)?"
        r"(?:clinic|କ୍ଲିନିକ୍|କ୍ଲିନିକ)\s+(?:address(?:\s*-\s*ଟା)?|ଠିକଣା(?:ଟା)?)"
        r"\s*(?:ଟିକେ\s+)?(?:କହିଥାନ୍ତେ|କହିବେ|କହନ୍ତୁ|କୁହନ୍ତୁ)\s*[?.!।]*$",
        re.IGNORECASE,
    ),
)


def is_clinic_address_only(text: str) -> bool:
    """Match only a complete address question, not one with another request."""
    value = " ".join((text or "").strip().split())
    return any(pattern.fullmatch(value) for pattern in _ADDRESS_ONLY)
