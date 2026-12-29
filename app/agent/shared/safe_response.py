"""Detect machine-readable tool output that must not be spoken to callers."""
import json
import re

_TOOL_MARKERS = re.compile(
    r"\bto\s*=\s*(?:functions|tools)\s*[.:/]\s*[\w-]+|"
    r"<\s*(?:tool_call|function_call)\b|"
    r"<\|(?:tool_call|function_call|start_header_id|end_header_id)\|>|"
    r"\b(?:tool_calls|function_call)[\"']?\s*[:=]|"
    r"[\"'](?:next_intake_field|simple_intake_update|injury_details_needed)[\"']\s*:",
    re.IGNORECASE,
)


def contains_internal_output(content: object) -> bool:
    """Fail closed for serialized tool instructions or JSON objects in speech."""
    if not isinstance(content, str):
        return True
    if _TOOL_MARKERS.search(content):
        return True
    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\{\[]", content):
        try:
            value, _ = decoder.raw_decode(content[match.start():])
        except (ValueError, RecursionError):
            continue
        if isinstance(value, (dict, list)):
            return True
    return False
