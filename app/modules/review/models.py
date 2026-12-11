"""The `reviews` and `review_reports` tables (spec 7.2, 8.11). Only the Review module writes
them.

A review belongs to one completed booking (REV-R2, REV-R3: `booking_id` is unique) and rates the
listing that booking was for. Hidden reviews stay stored but no longer count in the listing's
rating. A user reports a review at most once (`UNIQUE (review_id, reporter_id)`); an admin's
hide or restore resolves the open reports (REV-R4).
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

REVIEW_STATUSES = ("VISIBLE", "HIDDEN")
REPORT_STATUSES = ("OPEN", "RESOLVED")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 5", name="rating"),
        CheckConstraint(_in("status", REVIEW_STATUSES), name="status"),
        # A listing's reviews, newest first, and its rating.
        Index("reviews_listing_idx", "spot_id", text("created_at DESC")),
        Index("reviews_user_idx", "user_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), unique=True)
    spot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parking_spots.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    rating: Mapped[int] = mapped_column(SmallInteger)
    comment: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="VISIBLE", default="VISIBLE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReviewReport(Base):
    __tablename__ = "review_reports"
    __table_args__ = (
        UniqueConstraint("review_id", "reporter_id"),  # one report per user (REV-F5)
        CheckConstraint(_in("status", REPORT_STATUSES), name="status"),
        Index("review_reports_open_idx", "created_at", postgresql_where=text("status = 'OPEN'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    review_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("reviews.id"))
    reporter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="OPEN", default="OPEN")
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
