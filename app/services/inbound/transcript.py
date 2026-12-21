import json
import logging

from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.agent.llm import get_llm
from app.database import get_session
from app.models.call_message import CallMessage

logger = logging.getLogger(__name__)

TRANSLATE_BATCH = 30   # lines per translation request

TRANSLATE_PROMPT = (
    "You translate lines of a phone call between a clinic's AI assistant and a patient into simple English. "
    "The lines may be in Odia, Hindi or English (English lines stay as they are). Keep names and numbers. "
    "Return ONLY a JSON array of strings with exactly the same number of items, in the same order."
)


def append_message(call_id, caller_id, phone, role, text, seq, language=None) -> bool:
    """Save one line. If (call_id, seq) already exists (a retry), nothing happens. A failure is logged, never raised."""
    try:
        with get_session() as db:
            stmt = pg_insert(CallMessage).values(
                call_id=call_id, caller_id=caller_id, phone=phone,
                role=role, text=text, seq=seq, language=language,
            )
            db.execute(stmt.on_conflict_do_nothing(index_elements=["call_id", "seq"]))
        return True
    except Exception:
        logger.exception("❌ [Transcript] Could not save line %s of call %s", seq, call_id)
        return False


def max_seq(call_id: str) -> int:
    """Highest line number saved for this call (0 if none). A resumed call continues from here."""
    try:
        with get_session() as db:
            return db.scalar(select(func.coalesce(func.max(CallMessage.seq), 0)).where(CallMessage.call_id == call_id)) or 0
    except Exception:
        logger.exception("❌ [Transcript] Could not read the last line number of call %s", call_id)
        return 0


def get_transcript(call_id: str) -> list[dict]:
    """The conversation in order, for the dashboard: raw text plus the English copy when it exists."""
    with get_session() as db:
        rows = db.scalars(select(CallMessage).where(CallMessage.call_id == call_id).order_by(CallMessage.seq))
        return [
            {"seq": r.seq, "role": r.role, "text": r.text, "text_en": r.text_en, "language": r.language,
             "at": r.created_at.isoformat() if r.created_at else None}
            for r in rows
        ]


def _parse_translations(raw: str, expected: int) -> list[str] | None:
    """Read the model's answer. Returns None unless it is a JSON array of exactly `expected` strings."""
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[4:] if raw.lower().startswith("json") else raw
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if isinstance(data, list) and len(data) == expected and all(isinstance(item, str) for item in data):
        return data
    return None


def translate_call(call_id: str) -> int:
    """Fill text_en for the lines of this call that have none. On any failure they stay NULL (the dashboard shows the original)."""
    with get_session() as db:
        pending = [(r.id, r.text) for r in db.scalars(
            select(CallMessage)
            .where(CallMessage.call_id == call_id, CallMessage.text_en.is_(None))
            .order_by(CallMessage.seq)
        )]
    if not pending:
        return 0

    updated = 0
    for start in range(0, len(pending), TRANSLATE_BATCH):
        batch = pending[start:start + TRANSLATE_BATCH]
        try:
            reply = get_llm().invoke([
                SystemMessage(TRANSLATE_PROMPT),
                HumanMessage(json.dumps([text for _, text in batch], ensure_ascii=False)),
            ])
            translations = _parse_translations(getattr(reply, "content", ""), len(batch))
            if translations is None:
                logger.warning("⚠️ [Transcript] Unusable translation for call %s", call_id)
                continue
            with get_session() as db:
                for (row_id, _), english in zip(batch, translations):
                    db.execute(update(CallMessage).where(CallMessage.id == row_id).values(text_en=english))
            updated += len(batch)
        except Exception:
            logger.exception("❌ [Transcript] Translation failed for call %s", call_id)
    return updated