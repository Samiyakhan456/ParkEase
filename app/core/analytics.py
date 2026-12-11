"""`analytics_events` (spec 7.2): business events for the metrics of spec 20.3, such as
`BOOKING_CONFLICT` (a booking request that found no free slot) and `BOOKING_CREATED` (with
the search session it came from). Payloads carry ids and codes, never personal data."""

import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Index, Text, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core import clock
from app.core.db import Base

BOOKING_CONFLICT = "BOOKING_CONFLICT"
# A booking made, with the X-Search-Session it came from (search-to-booking time, spec 20.3).
BOOKING_CREATED = "BOOKING_CREATED"
SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def clean_session_id(raw: str | None) -> str | None:
    """An `X-Search-Session` value worth keeping (DECISIONS D27); anything else is ignored, so
    analytics never breaks a request."""
    return raw if raw is not None and SESSION_ID.match(raw) else None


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


def count(session: Session, event_type: str, start: datetime, end: datetime) -> int:
    """Events of one type in [start, end)."""
    return int(
        session.scalar(
            select(func.count())
            .select_from(AnalyticsEvent)
            .where(
                AnalyticsEvent.event_type == event_type,
                AnalyticsEvent.created_at >= start,
                AnalyticsEvent.created_at < end,
            )
        )
        or 0
    )


def first_by_session(
    session: Session, event_type: str, start: datetime, end: datetime
) -> dict[str, datetime]:
    """Each search session's first event of one type in [start, end)."""
    rows = session.execute(
        select(AnalyticsEvent.session_id, func.min(AnalyticsEvent.created_at))
        .where(
            AnalyticsEvent.event_type == event_type,
            AnalyticsEvent.session_id.is_not(None),
            AnalyticsEvent.created_at >= start,
            AnalyticsEvent.created_at < end,
        )
        .group_by(AnalyticsEvent.session_id)
    ).all()
    return {str(row[0]): row[1] for row in rows}
