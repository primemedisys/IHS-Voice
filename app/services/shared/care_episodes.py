"""
app/services/shared/care_episodes.py
────────────────────────────────────
Read side of care episodes. Episodes are opened and closed ONLY by move_patient_stage
(app/services/shared/stages.py), so they can never get out of step with the patient's stage.
"""

from sqlalchemy import select

from app.database import get_session
from app.models.care_episode import CareEpisode
from app.services.shared.stages import active_episode


def episode_dict(episode: CareEpisode) -> dict:
    return {
        "id": episode.id,
        "patient_id": episode.patient_id,
        "stage": episode.stage,
        "status": episode.status,
        "started_at": episode.started_at.isoformat() if episode.started_at else None,
        "ended_at": episode.ended_at.isoformat() if episode.ended_at else None,
        "created_by": episode.created_by,
    }


def get_active_episode(patient_id: int) -> dict | None:
    with get_session() as db:
        episode = active_episode(db, patient_id)
        return episode_dict(episode) if episode else None


def list_episodes(patient_id: int) -> list[dict]:
    """The whole history, newest first. Closed episodes are never removed."""
    with get_session() as db:
        rows = db.scalars(select(CareEpisode).where(CareEpisode.patient_id == patient_id)
                          .order_by(CareEpisode.id.desc()))
        return [episode_dict(r) for r in rows]
