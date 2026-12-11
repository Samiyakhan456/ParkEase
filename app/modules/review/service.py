"""Review service (spec 8.11): the only code that writes `reviews` and `review_reports`.

A driver reviews a booking of theirs once it is `COMPLETED` (REV-R1), once (REV-R2: the
unique `booking_id`, inserted with ON CONFLICT DO NOTHING, so two tabs submitting at once get
one review and one `ALREADY_REVIEWED`). Every change to what counts (a new review, an admin
hiding or restoring one) recomputes the listing's `rating_avg` and `rating_count` from the
visible reviews in the same transaction (REV-R4). The listing's row is locked first, so
reviews of one listing arriving together are counted one after another and none is lost.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import audit, clock
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal
from app.core.errors import AppError
from app.core.logging import get_logger
from app.modules.booking import service as booking_service
from app.modules.host import service as host_service
from app.modules.identity import service as identity_service
from app.modules.listing import service as listing_service
from app.modules.review.models import Review, ReviewReport
from app.modules.review.schemas import (
    AdminReport,
    AdminReportPage,
    HostRatings,
    ListingReviews,
    ModerateRequest,
    MyReviews,
    PublicReview,
    ReportRequest,
    ReportResponse,
    ReportStatus,
    ReviewRequest,
    ReviewResponse,
)

log = get_logger(__name__)

TWO_PLACES = Decimal("0.01")


def _not_found() -> AppError:
    return AppError("NOT_FOUND", "No such review.", 404)


def _booking_not_found() -> AppError:
    return AppError("NOT_FOUND", "No such booking.", 404)


def _response(review: Review) -> ReviewResponse:
    return ReviewResponse(
        id=review.id,
        booking_id=review.booking_id,
        listing_id=review.spot_id,
        rating=review.rating,
        comment=review.comment,
        status=review.status,
        created_at=review.created_at,
    )


def _first_name(name: str | None) -> str:
    words = (name or "").split()
    return words[0] if words else "A driver"


def _recompute(session: Session, listing_id: uuid.UUID) -> None:
    """REV-R4: the listing's rating from its visible reviews, in the caller's transaction."""
    average, count = session.execute(
        select(func.avg(Review.rating), func.count()).where(
            Review.spot_id == listing_id, Review.status == "VISIBLE"
        )
    ).one()
    rounded = Decimal(average or 0).quantize(TWO_PLACES)
    listing_service.set_rating(session, listing_id, rounded, int(count))


# ---------- REV-F1, F2: submit ----------


def submit(
    session: Session, principal: Principal, booking_id: uuid.UUID, data: ReviewRequest
) -> ReviewResponse:
    """Review a completed booking of yours (REV-R1 to R3)."""
    booking = booking_service.notice_bookings(session, [booking_id]).get(booking_id)
    if booking is None or booking.user_id != principal.user_id:
        raise _booking_not_found()
    if booking.status != "COMPLETED":
        raise AppError(
            "INVALID_TRANSITION",
            "Only a completed booking can be reviewed: review it after you leave.",
            409,
            {"status": booking.status},
        )
    listing_service.lock_for_rating(session, booking.listing_id)
    review_id = session.scalar(
        pg_insert(Review)
        .values(
            id=uuid.uuid4(),
            booking_id=booking.id,
            spot_id=booking.listing_id,
            user_id=principal.user_id,
            rating=data.rating,
            comment=data.comment,
            created_at=clock.now(),
        )
        .on_conflict_do_nothing(index_elements=[Review.booking_id])
        .returning(Review.id)
    )
    if review_id is None:
        session.rollback()
        raise AppError("ALREADY_REVIEWED", "You have already reviewed this booking.", 409)
    _recompute(session, booking.listing_id)
    review = session.get(Review, review_id)
    if review is None:  # pragma: no cover - inserted just above, in this transaction
        raise _not_found()
    response = _response(review)
    session.commit()
    log.info("review.submitted", review_id=str(review_id), booking_id=str(booking_id))
    return response


def my_reviews(session: Session, principal: Principal, limit: int) -> MyReviews:
    """Your own reviews, hidden ones included, newest first (My bookings)."""
    reviews = session.execute(
        select(Review)
        .where(Review.user_id == principal.user_id)
        .order_by(Review.created_at.desc(), Review.id)
        .limit(limit)
    ).scalars()
    return MyReviews(items=[_response(review) for review in reviews])


# ---------- REV-F3, F4: read ----------


def listing_reviews(
    session: Session, listing_id: uuid.UUID, limit: int, offset: int
) -> ListingReviews:
    """A listing's visible reviews, newest first, with its rating and star counts (REV-F3)."""
    if listing_service.host_id_of(session, listing_id) is None:
        raise AppError("NOT_FOUND", "No such listing.", 404)
    visible = (Review.spot_id == listing_id, Review.status == "VISIBLE")
    stars = dict(
        session.execute(
            select(Review.rating, func.count()).where(*visible).group_by(Review.rating)
        ).all()
    )
    distribution = [int(stars.get(star, 0)) for star in range(1, 6)]
    total = sum(distribution)
    average = (
        Decimal(sum(star * n for star, n in enumerate(distribution, start=1)) / total)
        if total
        else Decimal(0)
    )
    reviews = list(
        session.execute(
            select(Review)
            .where(*visible)
            .order_by(Review.created_at.desc(), Review.id)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    authors = identity_service.get_users(session, {review.user_id for review in reviews})
    return ListingReviews(
        listing_id=listing_id,
        rating_avg=float(average.quantize(TWO_PLACES)),
        rating_count=total,
        distribution=distribution,
        items=[
            PublicReview(
                id=review.id,
                rating=review.rating,
                comment=review.comment,
                author=_first_name(
                    authors[review.user_id].name if review.user_id in authors else None
                ),
                created_at=review.created_at,
            )
            for review in reviews
        ],
        limit=limit,
        offset=offset,
        total=total,
    )


def host_ratings(session: Session, host_id: uuid.UUID) -> HostRatings:
    """REV-F4: the host's rating across all their listings, weighted by review count (the
    average of every visible review of their listings)."""
    if host_service.get_standing(session, host_id) is None:
        raise AppError("NOT_FOUND", "No such host.", 404)
    listing_ids = listing_service.listing_ids_of_host(session, host_id)
    average, count, rated = (None, 0, 0)
    if listing_ids:
        average, count, rated = session.execute(
            select(
                func.avg(Review.rating), func.count(), func.count(Review.spot_id.distinct())
            ).where(Review.spot_id.in_(listing_ids), Review.status == "VISIBLE")
        ).one()
    return HostRatings(
        host_id=host_id,
        rating_avg=float(Decimal(average or 0).quantize(TWO_PLACES)),
        rating_count=int(count),
        listings_rated=int(rated),
    )


@dataclass(frozen=True)
class RatingChange:
    """A host's rating now and before `since`, and the reviews since (the weekly digest)."""

    now: Decimal | None
    before: Decimal | None
    new_reviews: int


def host_rating_change(session: Session, host_id: uuid.UUID, since: datetime) -> RatingChange:
    listing_ids = listing_service.listing_ids_of_host(session, host_id)
    if not listing_ids:
        return RatingChange(None, None, 0)
    earlier = Review.created_at < since
    now, before, new = session.execute(
        select(
            func.avg(Review.rating),
            func.avg(Review.rating).filter(earlier),
            func.count().filter(~earlier),
        ).where(Review.spot_id.in_(listing_ids), Review.status == "VISIBLE")
    ).one()

    def rounded(value: Any) -> Decimal | None:
        return None if value is None else Decimal(value).quantize(TWO_PLACES)

    return RatingChange(rounded(now), rounded(before), int(new))


# ---------- REV-F5: report ----------


def report(
    session: Session, principal: Principal, review_id: uuid.UUID, data: ReportRequest
) -> ReportResponse:
    """Report a visible review (REV-F5). Reporting it again returns the same report."""
    review = session.get(Review, review_id)
    if review is None or review.status != "VISIBLE":
        raise _not_found()
    if review.user_id == principal.user_id:
        raise AppError("FORBIDDEN", "You can't report your own review.", 403)
    session.execute(
        pg_insert(ReviewReport)
        .values(
            id=uuid.uuid4(),
            review_id=review_id,
            reporter_id=principal.user_id,
            reason=data.reason,
            created_at=clock.now(),
        )
        .on_conflict_do_nothing(index_elements=[ReviewReport.review_id, ReviewReport.reporter_id])
    )
    report = session.execute(
        select(ReviewReport).where(
            ReviewReport.review_id == review_id, ReviewReport.reporter_id == principal.user_id
        )
    ).scalar_one()
    response = ReportResponse(
        id=report.id,
        review_id=review_id,
        status=report.status,
        created_at=report.created_at,
    )
    session.commit()
    log.info("review.reported", review_id=str(review_id), report_id=str(report.id))
    return response


# ---------- REV-R4: moderation ----------


def list_reports(
    session: Session, status: ReportStatus | None, limit: int, offset: int
) -> AdminReportPage:
    """The admin queue of reported reviews, oldest first (REV-R4)."""
    conditions: list[ColumnElement[bool]] = []
    if status is not None:
        conditions.append(ReviewReport.status == status)
    total = session.scalar(select(func.count()).select_from(ReviewReport).where(*conditions))
    rows = session.execute(
        select(ReviewReport, Review)
        .join(Review, Review.id == ReviewReport.review_id)
        .where(*conditions)
        .order_by(ReviewReport.created_at, ReviewReport.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return AdminReportPage(
        items=[
            AdminReport(
                id=report.id,
                review=_response(review),
                author_id=review.user_id,
                reporter_id=report.reporter_id,
                reason=report.reason,
                status=report.status,
                created_at=report.created_at,
                resolved_by=report.resolved_by,
                resolved_at=report.resolved_at,
            )
            for report, review in rows
        ],
        limit=limit,
        offset=offset,
        total=total or 0,
    )


def moderate(
    session: Session,
    principal: Principal,
    review_id: uuid.UUID,
    data: ModerateRequest,
    meta: RequestMeta,
) -> ReviewResponse:
    """REV-R4: hide or restore a review, with a reason (audited). The listing's rating is
    recomputed and the review's open reports are resolved in the same transaction."""
    listing_id = session.scalar(select(Review.spot_id).where(Review.id == review_id))
    if listing_id is None:
        raise _not_found()
    listing_service.lock_for_rating(session, listing_id)
    review = session.get(Review, review_id, populate_existing=True)
    if review is None:  # pragma: no cover - its listing was just found, and reviews stay
        raise _not_found()
    before: dict[str, Any] = {"status": review.status}
    review.status = "HIDDEN" if data.action == "hide" else "VISIBLE"
    now = clock.now()
    resolved = session.execute(
        update(ReviewReport)
        .where(ReviewReport.review_id == review_id, ReviewReport.status == "OPEN")
        .values(status="RESOLVED", resolved_by=principal.user_id, resolved_at=now)
        .returning(ReviewReport.id)
    ).all()
    session.flush()
    _recompute(session, listing_id)
    audit.record(
        session,
        action=f"review.{data.action}",
        entity_type="review",
        entity_id=review.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.ADMINISTER),
        meta=meta,
        before=before,
        after={"status": review.status, "reason": data.reason, "reports_resolved": len(resolved)},
    )
    response = _response(review)
    session.commit()
    log.info("review.moderated", review_id=str(review_id), action=data.action)
    return response
