"""Care episodes (pre-op / post-op history) for one patient."""

from fastapi import APIRouter, Depends, HTTPException

from app.routes.v1.appointments import _require_key
from app.services.shared import care_episodes as episode_service

router = APIRouter(prefix="/patients", tags=["care-episodes"], dependencies=[Depends(_require_key)])


@router.get("/{patient_id}/episodes")
def list_patient_episodes(patient_id: int) -> list[dict]:
    return episode_service.list_episodes(patient_id)


@router.get("/{patient_id}/episodes/active")
def active_patient_episode(patient_id: int) -> dict:
    episode = episode_service.get_active_episode(patient_id)
    if not episode:
        raise HTTPException(status_code=404, detail="No active care episode.")
    return episode
