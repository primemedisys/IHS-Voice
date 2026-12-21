"""Bulk reminder campaigns: preview counts, schedule many, cancel a batch."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.routes.v1.appointments import _require_key
from app.services.outbound import campaigns as campaign_service

router = APIRouter(prefix="/campaigns", tags=["campaigns"], dependencies=[Depends(_require_key)])


class CampaignPreview(BaseModel):
    stage: str = "opd"
    patient_ids: list[int] = Field(min_length=1, max_length=1000)
    appointment_at: datetime


class CampaignCreate(CampaignPreview):
    name: str = Field(min_length=1, max_length=200)
    scheduled_call_at: datetime
    reminder_message: str = Field(min_length=1, max_length=4000)
    language: str | None = None
    created_by: str | None = Field(default=None, max_length=100)


class CampaignCancel(BaseModel):
    updated_by: str | None = Field(default=None, max_length=100)


def _bad_request(error: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(error))


@router.post("/preview")
def preview_campaign(body: CampaignPreview) -> dict:
    """Who can be called, who cannot, and why. Writes nothing."""
    try:
        return campaign_service.preview(
            body.stage, body.patient_ids, body.appointment_at)
    except ValueError as error:
        raise _bad_request(error)


@router.post("", status_code=201)
def create_campaign(body: CampaignCreate) -> dict:
    try:
        return campaign_service.create(
            name=body.name,
            stage=body.stage,
            patient_ids=body.patient_ids,
            appointment_at=body.appointment_at,
            scheduled_call_at=body.scheduled_call_at,
            reminder_message=body.reminder_message,
            language=body.language,
            created_by=body.created_by,
        )
    except ValueError as error:
        raise _bad_request(error)


@router.get("")
def list_campaigns(status: str | None = None, limit: int = 100) -> list[dict]:
    return campaign_service.list_campaigns(status, limit)


@router.get("/{campaign_id}")
def get_campaign(campaign_id: int) -> dict:
    campaign = campaign_service.get_campaign(campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found.")
    return campaign


@router.get("/{campaign_id}/patients")
def campaign_patients(campaign_id: int) -> list[dict]:
    rows = campaign_service.campaign_patients(campaign_id)
    if rows is None:
        raise HTTPException(status_code=404, detail="Campaign not found.")
    return rows


@router.post("/{campaign_id}/cancel")
def cancel_campaign(campaign_id: int, body: CampaignCancel | None = None) -> dict:
    campaign = campaign_service.cancel(campaign_id, body.updated_by if body else None)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found.")
    return campaign
