"""`analytics_events` (spec 7.2): business events for the metrics of spec 20.3, such as
`BOOKING_CONFLICT` (a booking request that found no free slot). Payloads carry ids and
codes, never personal data."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core import clock
from app.core.db import Base

BOOKING_CONFLICT = "BOOKING_CONFLICT"


class AnalyticsEvent(Base):
    __tablename__ = "analytics_events"
    __table_args__ = (Index("analytics_events_type_idx", "event_type", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # bigserial
    event_type: Mapped[str] = mapped_column(Text)
    user_id: Mapped[uuid.UUID | None]
    session_id: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def record(
    session: Session,
    event_type: str,
    *,
    user_id: uuid.UUID | None = None,
    session_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    session.add(
        AnalyticsEvent(
            event_type=event_type,
            user_id=user_id,
            session_id=session_id,
            payload=payload,
            created_at=clock.now(),
        )
    )
