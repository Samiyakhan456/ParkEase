"""Notification API models (spec 8.13)."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class NotificationResponse(BaseModel):
    id: uuid.UUID
    type: str = Field(description="What happened, e.g. booking_confirmed")
    title: str
    body: str
    link: str | None = Field(description="A page of the site to open, or null")
    booking_id: uuid.UUID | None = Field(description="The booking it is about, if any")
    read: bool
    created_at: datetime
    read_at: datetime | None


class NotificationPage(BaseModel):
    items: list[NotificationResponse]
    unread_count: int = Field(description="All unread in-app notifications, not only this page")
    limit: int
    offset: int
    total: int


class ReadAllResponse(BaseModel):
    marked: int = Field(description="How many notifications were marked read")
