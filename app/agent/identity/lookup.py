"""
app/agent/identity/lookup.py

Extract identity information from one caller turn.
Used by the inbound identity nodes.
"""

import logging
import re
import time
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage # type: ignore
from pydantic import BaseModel, Field, field_validator

from app.agent.llm import get_llm

logger = logging.getLogger(__name__)

_EXPLICIT_NAME = re.compile(
    r"^(?:my name is|i am called|ମୋ ନାଁ ହେଲା|ମୋ ନାମ ହେଲା|मेरा नाम है)\s+"
    r"([A-Za-z]+(?:[ '-][A-Za-z]+){1,3})[.!।]?$",
    re.IGNORECASE,
)
_NOT_NAME_WORDS = {
    "a", "about", "actually", "age", "am", "and", "appointment", "but", "call",
    "can", "doctor", "for", "from", "hello", "help", "i", "is", "my", "name", "no",
    "not", "pain", "please", "sorry", "thank", "the", "to", "want", "yes", "years",
}


def quick_new_caller_name(text: str) -> str | None:
    """Accept only an explicit self-introduction followed by a Latin-script name."""
    match = _EXPLICIT_NAME.fullmatch(" ".join((text or "").strip().split()))
    if not match:
        return None
    name = match.group(1)
    if any(word.casefold() in _NOT_NAME_WORDS for word in re.split(r"[ '-]+", name)):
        return None
    return name

IdentityStage = Literal[
    "confirm_name",
    "verify_name",
    "verify_age",
    "verify_confirm_age",
    "new_name",
    "new_age",
    "new_confirm_age",
]


class IdentityTurn(BaseModel):
    """Only information clearly stated by the caller in this turn."""

    full_name: str | None = Field(
        default=None,
        description="Full name spoken by the caller, transliterated into Latin letters.",
    )
    age: int | None = Field(
        default=None,
        description="Age in years only when the caller clearly states their age as a number.",
    )
    confirmation: Literal["yes", "no", "unclear"] = Field(
        default="unclear",
        description="Answer to the yes/no confirmation question (name or age), if explicitly given.",
    )
    refused: bool = Field(
        default=False,
        description="True only if the caller explicitly refuses identity verification.",
    )
    third_party: bool = Field(
        default=False,
        description="True only if the caller explicitly says they are someone else.",
    )

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if not value:
            return None
        return " ".join(value.split()) or None

    @field_validator("age", mode="before")
    @classmethod
    def validate_age(cls, value):
        if value is None or value == "" or isinstance(value, bool):
            return None
        try:
            number = int(float(value))
        except (TypeError, ValueError, OverflowError):
            return None
        return number if 0 <= number <= 120 else None


class LocationTurn(BaseModel):
    location: str | None = Field(
        default=None, max_length=200,
        description="The stated area transliterated into English letters and digits.",
    )
    refused: bool = False

    @field_validator("location")
    @classmethod
    def english_location(cls, value: str | None) -> str | None:
        if not value:
            return None
        value = " ".join(value.split())
        # Never silently save the original script if transliteration failed.
        if not value.isascii() or not any(c.isalnum() for c in value):
            return None
        return value


def extract_location_turn(text: str) -> LocationTurn | None:
    """Extract only an explicitly stated area; do not infer one from the phone."""
    try:
        return get_llm().with_structured_output(LocationTurn).invoke([
            SystemMessage(
                "Extract the caller's stated locality or area, which may be spoken in English, "
                "Hindi or Odia. Write the location using English letters and digits only: "
                "transliterate the place name, and translate location words when needed. "
                "Examples: ଭୁବନେଶ୍ୱର -> Bhubaneswar; ନୟାପଲ୍ଲୀ -> Nayapalli; "
                "यूनिट ४ -> Unit 4; ବରମୁଣ୍ଡା ପାଖରେ -> near Baramunda. "
                "Use an approximate spelling if needed, but do not invent or infer a place. "
                "Return null if no location is clearly stated. Set refused if the caller "
                "does not want to share it."
            ),
            HumanMessage(text),
        ])
    except Exception:
        logger.exception("Location extraction failed")
        return None


def extract_identity_turn(text: str, stage: IdentityStage) -> IdentityTurn | None:
    """Extract facts from one turn. Return None if extraction fails."""
    started = time.perf_counter()
    try:
        return get_llm().with_structured_output(IdentityTurn).invoke([
            SystemMessage(
                "Extract only what the caller explicitly says. "
                "The caller may speak English, Hindi or Odia. "
                "Transliterate spoken names into Latin letters. "
                "Extract age in whole years only when the caller clearly states their age "
                "(for example 'I am 22', '22 years', 'बाईस साल', 'ବାଇଶି ବର୍ଷ'). "
                "Do not calculate an age from a date of birth and never ask for a date of birth. "
                "Never guess missing details or copy a name from a question. "
                "Set confirmation to yes or no only when the caller explicitly "
                "answers a yes/no confirmation question about their name or age. Otherwise use unclear. "
                "Set refused only for an explicit refusal to verify identity. "
                "Set third_party only if the caller says they are someone else. "
                f"The current identity stage is: {stage}."
            ),
            HumanMessage(text),
        ])
    except Exception:
        logger.exception("Identity extraction failed")
        return None
    finally:
        logger.info("⏱️ [Identity] OpenAI extraction stage=%s %.2fs",
                    stage, time.perf_counter() - started)
