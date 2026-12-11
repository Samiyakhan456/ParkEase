"""Dispute API models (spec 8.15)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DisputeStatus = Literal["OPEN", "UNDER_REVIEW", "RESOLVED", "REJECTED"]
Side = Literal["DRIVER", "HOST"]


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OpenDisputeRequest(_WriteModel):
    reason: str = Field(min_length=10, max_length=1000, description="What went wrong")


class DisputeResponse(BaseModel):
    id: uuid.UUID
    booking_id: uuid.UUID
    opened_as: Side = Field(description="Which side opened it")
    reason: str
    status: DisputeStatus
    resolution: str | None = Field(description="The admin's answer, once settled")
    refund_paise: int = Field(description="Refund granted with the resolution (0 if none)")
    created_at: datetime
    resolved_at: datetime | None


class DisputeList(BaseModel):
    items: list[DisputeResponse]


class AdminDispute(DisputeResponse):
    opened_by: uuid.UUID
    driver_id: uuid.UUID
    host_user_id: uuid.UUID
    listing_id: uuid.UUID
    booking_status: str
    booking_amount_paise: int
    resolved_by: uuid.UUID | None
    updated_at: datetime


class AdminDisputePage(BaseModel):
    items: list[AdminDispute]
    limit: int
    offset: int
    total: int


class UpdateDisputeRequest(_WriteModel):
    """Start reviewing, or settle: RESOLVED (optionally with a refund) or REJECTED, with an
    answer both sides will read."""

    status: Literal["UNDER_REVIEW", "RESOLVED", "REJECTED"]
    resolution: str | None = Field(default=None, min_length=3, max_length=1000)
    refund_paise: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> "UpdateDisputeRequest":
        if self.status != "UNDER_REVIEW" and not self.resolution:
            raise ValueError("resolution is required to resolve or reject a dispute")
        if self.refund_paise and self.status != "RESOLVED":
            raise ValueError("a refund can only come with status RESOLVED")
        return self
