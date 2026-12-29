"""
app/agent/shared/spoken.py
──────────────────────────
Turn a date/time into the words a caller hears, in the call language.
"""

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

_MONTHS = {
    "hi": ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"],
    "or": ["ଜାନୁଆରୀ", "ଫେବୃଆରୀ", "ମାର୍ଚ୍ଚ", "ଏପ୍ରିଲ", "ମେ", "ଜୁନ", "ଜୁଲାଇ", "ଅଗଷ୍ଟ", "ସେପ୍ଟେମ୍ବର", "ଅକ୍ଟୋବର", "ନଭେମ୍ବର", "ଡିସେମ୍ବର"],
}


def spoken_date(when: datetime, language: str) -> str:
    """'10 December' (or the Hindi / Odia month name), in Indian time."""
    local = when.astimezone(IST)
    months = _MONTHS.get(language)
    month = months[local.month - 1] if months else local.strftime("%B")
    return f"{local.day} {month}"


def spoken_time(when: datetime) -> str:
    """'11:00 AM', in Indian time."""
    return when.astimezone(IST).strftime("%I:%M %p").lstrip("0")
