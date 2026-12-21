"""Read-only clinic information and approved FAQ answers for the dashboard."""

from fastapi import APIRouter, Depends

from app.agent.shared.loader import load_clinic, load_doctor_answers
from app.routes.v1.appointments import _require_key

router = APIRouter(prefix="/clinic", tags=["clinic"], dependencies=[Depends(_require_key)])


@router.get("")
def get_clinic() -> dict:
    """Clinic details: doctor, address, timings and fees."""
    return {k: v for k, v in load_clinic().items() if not k.startswith("_")}


@router.get("/faqs")
def list_faqs() -> list[dict]:
    """Every doctor-approved FAQ the bot may answer."""
    return [
        {"id": str(i), **{k: v for k, v in f.items() if not k.startswith("_")}}
        for i, f in enumerate(load_doctor_answers().get("faqs") or [], start=1)
    ]
