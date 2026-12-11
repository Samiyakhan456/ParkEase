"""Review API models (spec 8.11)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ReviewStatus = Literal["VISIBLE", "HIDDEN"]
ReportStatus = Literal["OPEN", "RESOLVED"]


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ReviewRequest(_WriteModel):
    rating: int = Field(ge=1, le=5, description="1 to 5 stars")
    comment: str | None = Field(default=None, max_length=1000)

    @field_validator("comment")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return value or None


class ReviewResponse(BaseModel):
    """A review as its author and admins see it."""

    id: uuid.UUID
    booking_id: uuid.UUID
    listing_id: uuid.UUID
    rating: int
    comment: str | None
    status: ReviewStatus = Field(description="HIDDEN: an admin hid it; it no longer counts")
    created_at: datetime


class MyReviews(BaseModel):
    items: list[ReviewResponse]


class PublicReview(BaseModel):
    """A review as everyone sees it: the author's first name only."""

    id: uuid.UUID
    rating: int
    comment: str | None
    author: str = Field(description="The reviewer's first name")
    created_at: datetime


class ListingReviews(BaseModel):
    listing_id: uuid.UUID
    rating_avg: float = Field(description="Average of the visible reviews, 2 decimals; 0 if none")
    rating_count: int
    distribution: list[int] = Field(
        description="How many visible reviews gave 1, 2, 3, 4 and 5 stars (five numbers)"
    )
    items: list[PublicReview]
    limit: int
    offset: int
    total: int


class HostRatings(BaseModel):
    host_id: uuid.UUID
    rating_avg: float = Field(
        description="Across all the host's listings, weighted by review count (REV-F4)"
    )
    rating_count: int
    listings_rated: int = Field(description="How many of the host's listings have reviews")


class ReportRequest(_WriteModel):
    reason: str = Field(min_length=3, max_length=300)


class ReportResponse(BaseModel):
    id: uuid.UUID
    review_id: uuid.UUID
    status: ReportStatus
    created_at: datetime


class AdminReport(BaseModel):
    id: uuid.UUID
    review: ReviewResponse
    author_id: uuid.UUID
    reporter_id: uuid.UUID
    reason: str
    status: ReportStatus
    created_at: datetime
    resolved_by: uuid.UUID | None
    resolved_at: datetime | None


class AdminReportPage(BaseModel):
    items: list[AdminReport]
    limit: int
    offset: int
    total: int


class ModerateRequest(_WriteModel):
    action: Literal["hide", "restore"]
    reason: str = Field(min_length=3, max_length=300)
