"""Review endpoints (spec 8.11). HTTP only: rate limits and status codes here; every rule lives
in service.py."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, status

from app.core.auth import Capability, Principal
from app.core.deps import AdminDep, MetaDep, PrincipalDep, RateLimiterDep, SessionDep, require
from app.core.rate_limit import Rule
from app.modules.review import service
from app.modules.review.schemas import (
    AdminReportPage,
    HostRatings,
    ListingReviews,
    ModerateRequest,
    MyReviews,
    ReportRequest,
    ReportResponse,
    ReportStatus,
    ReviewRequest,
    ReviewResponse,
)

router = APIRouter()

# Rate limits (spec 16.3; values in docs/DECISIONS.md D66).
SUBMIT_PER_USER = Rule("review_submit_user", 20, 3600)
REPORT_PER_USER = Rule("review_report_user", 20, 3600)
READ_PER_IP = Rule("review_read_ip", 120, 60)

BookerDep = Annotated[Principal, Depends(require(Capability.BOOK_AND_PAY))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


@router.post(
    "/bookings/{booking_id}/review",
    response_model=ReviewResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Review a completed booking of yours, once (REV-F1, REV-R1, REV-R2)",
    responses={
        404: {"description": "Not your booking, or no such booking"},
        409: {"description": "INVALID_TRANSITION (not completed) or ALREADY_REVIEWED"},
    },
)
def submit_review(
    booking_id: uuid.UUID,
    data: ReviewRequest,
    principal: BookerDep,
    session: SessionDep,
    limiter: RateLimiterDep,
) -> ReviewResponse:
    limiter.enforce(SUBMIT_PER_USER, str(principal.user_id))
    return service.submit(session, principal, booking_id, data)


@router.get(
    "/reviews/mine",
    response_model=MyReviews,
    summary="Your reviews, newest first, hidden ones included",
)
def my_reviews(principal: BookerDep, session: SessionDep, limit: Limit = 100) -> MyReviews:
    return service.my_reviews(session, principal, limit)


@router.get(
    "/listings/{listing_id}/reviews",
    response_model=ListingReviews,
    summary="A listing's visible reviews, newest first, with its rating (REV-F3)",
)
def listing_reviews(
    listing_id: uuid.UUID,
    session: SessionDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
    limit: Limit = 10,
    offset: Offset = 0,
) -> ListingReviews:
    limiter.enforce(READ_PER_IP, meta.ip or "unknown")
    return service.listing_reviews(session, listing_id, limit, offset)


@router.get(
    "/hosts/{host_id}/ratings",
    response_model=HostRatings,
    summary="A host's rating across their listings, weighted by review count (REV-F4)",
)
def host_ratings(
    host_id: uuid.UUID, session: SessionDep, limiter: RateLimiterDep, meta: MetaDep
) -> HostRatings:
    limiter.enforce(READ_PER_IP, meta.ip or "unknown")
    return service.host_ratings(session, host_id)


@router.post(
    "/reviews/{review_id}/report",
    response_model=ReportResponse,
    summary="Report a review as inappropriate; reporting again returns the same report (REV-F5)",
    responses={403: {"description": "Your own review"}, 404: {"description": "No such review"}},
)
def report_review(
    review_id: uuid.UUID,
    data: ReportRequest,
    principal: PrincipalDep,
    session: SessionDep,
    limiter: RateLimiterDep,
) -> ReportResponse:
    limiter.enforce(REPORT_PER_USER, str(principal.user_id))
    return service.report(session, principal, review_id, data)


@router.get(
    "/admin/review-reports",
    response_model=AdminReportPage,
    summary="Reported reviews, oldest first (REV-R4)",
)
def review_reports(
    _: AdminDep,
    session: SessionDep,
    state: Annotated[ReportStatus | Literal["ALL"], Query(alias="status")] = "OPEN",
    limit: Limit = 50,
    offset: Offset = 0,
) -> AdminReportPage:
    return service.list_reports(session, None if state == "ALL" else state, limit, offset)


@router.post(
    "/admin/reviews/{review_id}/moderate",
    response_model=ReviewResponse,
    summary="Hide or restore a review, with a reason; the rating is recomputed (REV-R4)",
)
def moderate_review(
    review_id: uuid.UUID,
    data: ModerateRequest,
    principal: AdminDep,
    session: SessionDep,
    meta: MetaDep,
) -> ReviewResponse:
    return service.moderate(session, principal, review_id, data, meta)
