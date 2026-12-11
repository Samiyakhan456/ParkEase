"""Notification endpoints (spec 8.13): a signed-in user's in-app notifications. HTTP only;
the rules live in service.py."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.core.deps import PrincipalDep, RateLimiterDep, SessionDep
from app.core.rate_limit import Rule
from app.modules.notification import service
from app.modules.notification.schemas import (
    NotificationPage,
    NotificationResponse,
    ReadAllResponse,
)

router = APIRouter()

# Rate limits (spec 16.3; DECISIONS D61): the header bell asks on every page view.
LIST_PER_USER = Rule("notifications_list_user", 120, 60)
MARK_PER_USER = Rule("notifications_mark_user", 120, 60)

Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


@router.get(
    "/notifications",
    response_model=NotificationPage,
    summary="Your in-app notifications, newest first, with the unread count",
)
def list_notifications(
    principal: PrincipalDep,
    session: SessionDep,
    limiter: RateLimiterDep,
    unread: bool = False,
    limit: Limit = 20,
    offset: Offset = 0,
) -> NotificationPage:
    limiter.enforce(LIST_PER_USER, str(principal.user_id))
    return service.list_mine(session, principal, unread_only=unread, limit=limit, offset=offset)


@router.post(
    "/notifications/{notification_id}/read",
    response_model=NotificationResponse,
    summary="Mark one of your notifications read (idempotent)",
    responses={404: {"description": "Not yours, or no such notification"}},
)
def mark_read(
    notification_id: uuid.UUID,
    principal: PrincipalDep,
    session: SessionDep,
    limiter: RateLimiterDep,
) -> NotificationResponse:
    limiter.enforce(MARK_PER_USER, str(principal.user_id))
    return service.mark_read(session, principal, notification_id)


@router.post(
    "/notifications/read-all",
    response_model=ReadAllResponse,
    summary="Mark all your notifications read",
)
def mark_all_read(
    principal: PrincipalDep, session: SessionDep, limiter: RateLimiterDep
) -> ReadAllResponse:
    limiter.enforce(MARK_PER_USER, str(principal.user_id))
    return ReadAllResponse(marked=service.mark_all_read(session, principal))
