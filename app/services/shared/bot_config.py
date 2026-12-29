"""
app/services/shared/bot_config.py
─────────────────────────────────
Reads and writes the bot's knowledge in the `bot_config` table.

Rules:
  * validate BEFORE writing -> a broken save is rejected, the live text stays good
  * every save keeps the old value in bot_config_history
  * nothing is ever deleted
"""

import logging

from sqlalchemy import select

from app.database import get_session
from app.models.bot_config import BotConfig, BotConfigHistory

logger = logging.getLogger("voice.config")

# The four files the bot reads. The key is also the JSON file name in /data.
CONFIG_KEYS = ("clinic_info", "doctor_answers", "emergency_rules", "fixed_replies")


# ==================================================
# VALIDATION (runs at save time, never mid-call)
# ==================================================

def _check_doctor_answers(data: dict) -> list[str]:
    """Every entry the bot may quote must be complete."""
    problems = []
    for item in data.get("injury_guidance", []):
        if not (isinstance(item, dict) and item.get("topic") and item.get("answer")):
            problems.append(f"injury_guidance entry needs topic and answer: {item!r}")
    for item in data.get("faqs", []):
        if not (isinstance(item, dict) and item.get("q") and item.get("a")):
            problems.append(f"faqs entry needs q and a: {item!r}")
    for item in data.get("procedures", []):
        if not (isinstance(item, dict) and item.get("name")):
            problems.append(f"procedures entry needs a name: {item!r}")
    if not data.get("fallback"):
        problems.append("fallback is missing")
    return problems


def validate_key(key: str, value) -> None:
    """Raise ValueError when this save would break the bot."""
    if key not in CONFIG_KEYS:
        raise ValueError(f"Unknown config key '{key}'. Use one of: {', '.join(CONFIG_KEYS)}")
    if not isinstance(value, dict) or not value:
        raise ValueError("The value must be a non-empty JSON object.")

    if key == "doctor_answers":
        problems = _check_doctor_answers(value)
        if problems:
            raise ValueError("doctor_answers problems: " + "; ".join(problems))
    elif key == "fixed_replies":
        # imported here to avoid a circular import (the loader imports this module)
        from app.agent.shared.loader import REQUIRED_REPLIES

        missing = [name for name in REQUIRED_REPLIES if not value.get(name)]
        if missing:
            raise ValueError(f"These fixed replies are missing or empty: {missing}")


# ==================================================
# READ
# ==================================================

def read_value(key: str) -> dict | None:
    """The current value from the database, or None when the row does not exist yet."""
    with get_session() as db:
        row = db.get(BotConfig, key)
        if row is None or not row.is_active:
            return None
        return row.value


def read_active_values() -> dict[str, dict]:
    """Read all active bot configuration in one database transaction."""
    with get_session() as db:
        rows = db.scalars(select(BotConfig).where(BotConfig.is_active.is_(True)))
        return {row.key: row.value for row in rows if row.key in CONFIG_KEYS}


def _summary(row: BotConfig) -> dict:
    return {
        "key": row.key,
        "version": row.version,
        "is_active": row.is_active,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def list_config() -> list[dict]:
    """Every config file with its version and who changed it last (no values, small payload)."""
    with get_session() as db:
        return [_summary(row) for row in db.scalars(select(BotConfig).order_by(BotConfig.key))]


def get_config(key: str) -> dict | None:
    """One config file, value included, for the editor."""
    with get_session() as db:
        row = db.get(BotConfig, key)
        if row is None:
            return None
        return {**_summary(row), "value": row.value}


# ==================================================
# WRITE
# ==================================================

def save_config(key: str, value: dict, updated_by: str | None = None) -> dict:
    """Validate, keep the old copy in history, write the new one, bump the version."""
    validate_key(key, value)

    with get_session() as db:
        row = db.get(BotConfig, key)
        if row is None:
            row = BotConfig(key=key, value=value, version=1, updated_by=updated_by)
            db.add(row)
        else:
            db.add(BotConfigHistory(
                key=key, version=row.version, value=row.value, changed_by=updated_by,
            ))
            row.value = value
            row.version = row.version + 1
            row.updated_by = updated_by
        db.flush()
        db.refresh(row)
        return {**_summary(row), "value": row.value}


def history(key: str, limit: int = 50) -> list[dict]:
    """The last saves of one key, newest first."""
    with get_session() as db:
        rows = db.scalars(
            select(BotConfigHistory)
            .where(BotConfigHistory.key == key)
            .order_by(BotConfigHistory.id.desc())
            .limit(limit)
        )
        return [
            {
                "version": row.version,
                "changed_by": row.changed_by,
                "changed_at": row.changed_at.isoformat() if row.changed_at else None,
            }
            for row in rows
        ]


def rollback_config(key: str, version: int, updated_by: str | None = None) -> dict:
    """Put an old value back as a new version. History is never rewritten."""
    with get_session() as db:
        old = db.scalar(
            select(BotConfigHistory)
            .where(BotConfigHistory.key == key, BotConfigHistory.version == version)
            .order_by(BotConfigHistory.id.desc())
        )
        if old is None:
            raise ValueError(f"Version {version} of '{key}' was not found")
        value = old.value
    return save_config(key, value, updated_by)
