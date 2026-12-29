"""Add age verification (name + age, DOB optional) and refresh fixed replies.

Revision ID: a9c3e5f17b62
Revises: f8a2c6d9e4b1

Additive schema change: nullable `age` and `age_recorded_on` on patients, callers,
callbacks and inbound_inquiries. The bot verifies with name + age only; a stored
date of birth stays authoritative and existing DOB-only patients get their age
calculated from it.
"""

import json
from pathlib import Path

from alembic import op  # type: ignore
import sqlalchemy as sa

revision = "a9c3e5f17b62"
down_revision = "f8a2c6d9e4b1"
branch_labels = None
depends_on = None

_TABLES = ("patients", "callers", "callbacks", "inbound_inquiries")

# Fixed-reply keys added or reworded by the age-verification release.
_ADDED_KEYS = (
    "verify_ask_age",
    "confirm_age",
    "age_retry",
    "ask_how_help",
    "new_ask_age",
    "ask_age",
)
_CHANGED_KEYS = ("greeting", "ask_identity", "verify_ask_name", "verify_retry")
_REMOVED_KEYS = ("verify_ask_dob", "new_ask_dob", "ask_dob")


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def _merge_fixed_replies() -> None:
    """Add the age-verification reply keys and the new greeting to the DB copy.

    Other keys (including any staff edits) are preserved. The previous value is
    kept in bot_config_history and the version is bumped.
    """
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("bot_config"):
        return
    data_path = Path(__file__).resolve().parents[2] / "data" / "fixed_replies.json"
    if not data_path.exists():
        return
    file_data = json.loads(data_path.read_text(encoding="utf-8"))

    row = bind.execute(sa.text(
        "SELECT value, version FROM bot_config WHERE key = 'fixed_replies'"
    )).mappings().first()
    if not row:
        return
    current = row["value"]
    if isinstance(current, str):
        current = json.loads(current)
    if not isinstance(current, dict):
        return

    merged = dict(current)
    for key in _ADDED_KEYS:
        if key in file_data and key not in merged:
            merged[key] = file_data[key]
    for key in _CHANGED_KEYS:
        if key in file_data and merged.get(key) != file_data[key]:
            merged[key] = file_data[key]
    for key in _REMOVED_KEYS:
        merged.pop(key, None)

    if merged == current:
        return

    payload_old = json.dumps(current, ensure_ascii=False)
    payload_new = json.dumps(merged, ensure_ascii=False)
    postgres = bind.dialect.name == "postgresql"

    if postgres:
        bind.execute(sa.text(
            "INSERT INTO bot_config_history (key, version, value, changed_by) "
            "VALUES ('fixed_replies', :version, CAST(:value AS jsonb), 'migration:age_verification')"
        ), {"version": row["version"], "value": payload_old})
        bind.execute(sa.text(
            "UPDATE bot_config SET value = CAST(:value AS jsonb), version = version + 1, "
            "updated_by = 'migration:age_verification', updated_at = now() "
            "WHERE key = 'fixed_replies'"
        ), {"value": payload_new})
    else:
        bind.execute(sa.text(
            "INSERT INTO bot_config_history (key, version, value, changed_by) "
            "VALUES ('fixed_replies', :version, :value, 'migration:age_verification')"
        ), {"version": row["version"], "value": payload_old})
        bind.execute(sa.text(
            "UPDATE bot_config SET value = :value, version = version + 1, "
            "updated_by = 'migration:age_verification' WHERE key = 'fixed_replies'"
        ), {"value": payload_new})


def upgrade():
    inspector = sa.inspect(op.get_bind())
    existing_tables = set(inspector.get_table_names())
    for table in _TABLES:
        if table not in existing_tables:
            continue
        if not _has_column(table, "age"):
            op.add_column(table, sa.Column("age", sa.Integer(), nullable=True))
        if not _has_column(table, "age_recorded_on"):
            op.add_column(table, sa.Column("age_recorded_on", sa.Date(), nullable=True))
    _merge_fixed_replies()


def downgrade():
    # Only the schema columns are removed; the reply text and patient data are not reverted.
    for table in _TABLES:
        if not any(t == table for t in sa.inspect(op.get_bind()).get_table_names()):
            continue
        if _has_column(table, "age_recorded_on"):
            op.drop_column(table, "age_recorded_on")
        if _has_column(table, "age"):
            op.drop_column(table, "age")
