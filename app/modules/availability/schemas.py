"""Availability request and response models (spec 8.5). Times of day are "HH:MM" in the
listing's time zone (Asia/Kolkata); "24:00" may end a rule. Instants are ISO-8601 with an
offset."""

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.clock import UtcDatetime

ClockTime = Annotated[
    str,
    Field(pattern=r"^(([01][0-9]|2[0-3]):[0-5][0-9]|24:00)$", examples=["08:00", "24:00"]),
]
MAX_RULES = 70  # ten periods a day
MAX_BLOCK_LENGTH = timedelta(days=366)
ClosedReason = Literal["OUTSIDE_HOURS", "BLOCKED", "FULL"]


def minutes(value: str) -> int:
    hours, mins = value.split(":")
    return int(hours) * 60 + int(mins)


def clock_time(total_minutes: int) -> str:
    return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rule(_WriteModel):
    day_of_week: int = Field(ge=0, le=6, description="0 = Monday ... 6 = Sunday")
    start: ClockTime
    end: ClockTime = Field(description='"24:00" for the end of the day')

    @model_validator(mode="after")
    def _start_before_end(self) -> Self:
        if minutes(self.start) >= minutes(self.end):
            raise ValueError(
                "start must be before end on the same day (split overnight hours into two rules)"
            )
        return self


class PutRulesRequest(_WriteModel):
    rules: list[Rule] = Field(
        max_length=MAX_RULES,
        description="The complete weekly schedule. An empty list means open around the clock.",
    )


class RulesResponse(BaseModel):
    listing_id: uuid.UUID
    timezone: str
    always_open: bool = Field(description="True when there are no rules (open 24x7)")
    rules: list[Rule]


class BlockRequest(_WriteModel):
    start: UtcDatetime
    end: UtcDatetime
    reason: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _valid_period(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be later than start")
        if self.end - self.start > MAX_BLOCK_LENGTH:
            raise ValueError("a block may last at most 366 days")
        return self


class BlockResponse(BaseModel):
    id: uuid.UUID
    listing_id: uuid.UUID
    start: datetime
    end: datetime
    reason: str | None
    created_at: datetime


class BlockPage(BaseModel):
    items: list[BlockResponse]
    limit: int
    offset: int


class TimeWindow(BaseModel):
    start: datetime
    end: datetime | None = Field(
        description="None when the period is still free where the 14-day look-ahead stops"
    )


class AvailabilityResponse(BaseModel):
    """AVAIL-F4: can [start, end) be booked, and when is the listing free next."""

    listing_id: uuid.UUID
    start: datetime
    end: datetime
    timezone: str
    capacity: int
    free_slots: int = Field(
        description="Spaces with no booking anywhere in the window (spec 7.4); 0 when closed"
    )
    available: bool
    reason: ClosedReason | None = Field(
        description="Why the window cannot be booked: outside opening hours, blocked, or full"
    )
    next_free_windows: list[TimeWindow] = Field(
        description="Up to 5 periods in the next 14 days from `start` (or now) with a free "
        "space, inside opening hours"
    )
