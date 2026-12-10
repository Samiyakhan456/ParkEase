"""Geo tables (spec 7.2). Private to the Geo module."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Double, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SearchEvent(Base):
    """One row per search (GEO-R2), for the demand metrics of spec 20.3."""

    __tablename__ = "search_events"
    __table_args__ = (Index("search_events_created_idx", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # bigserial
    session_id: Mapped[str | None] = mapped_column(Text)  # X-Search-Session
    user_id: Mapped[uuid.UUID | None]  # signed-in searcher, if any
    # Search origin (the viewport centre for a bounding-box search), rounded (DECISIONS D27).
    lat: Mapped[float | None] = mapped_column(Double)
    lng: Mapped[float | None] = mapped_column(Double)
    radius_m: Mapped[int | None]
    filters: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    results_count: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
