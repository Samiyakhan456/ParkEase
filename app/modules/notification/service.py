"""Notification service (spec 8.13): the only code that writes `notifications`.

Notifications are created from outbox events and by two scheduled jobs (NOTIF-R1), inside the
caller's transaction, and never twice: every row has a `dedupe_key` of
`{type}:{subject id}:{user id}:{channel}`, inserted with ON CONFLICT DO NOTHING. In-app rows are
delivered by being stored. Email and SMS rows are sent by the worker's `send_due` job: it
claims due rows with SKIP LOCKED and a short lease, commits, sends with no transaction open,
then records the answer: `SENT`, or a retry with exponential backoff, or `FAILED` after five
attempts. A worker that dies mid-send leaves the lease to expire, so a message may be sent
twice but is never lost (at-least-once). Logs carry the channel, type and id, never the
address or the text.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import clock
from app.core.auth import Principal
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.messaging import OutgoingMessage
from app.core.metrics import NOTIFICATIONS_SENT
from app.core.outbox import backoff
from app.modules.booking import service as booking_service
from app.modules.booking.service import NoticeBooking
from app.modules.host import service as host_service
from app.modules.identity import service as identity_service
from app.modules.identity.schemas import UserResponse
from app.modules.listing import service as listing_service
from app.modules.notification import templates
from app.modules.notification.channels import Channels
from app.modules.notification.models import Notification
from app.modules.notification.schemas import NotificationPage, NotificationResponse
from app.modules.payment import service as payment_service
from app.modules.review import service as review_service

log = get_logger("app.notification")

MAX_ATTEMPTS = 5  # NOTIF-R1
RETRY_BASE_SECONDS = 30.0  # 30 s, 1 min, 2 min, 4 min between the five attempts
SEND_LEASE = timedelta(minutes=2)  # a row claimed by a worker that died is retried then
STARTING_SOON = timedelta(minutes=30)  # spec 8.13


def _not_found() -> AppError:
    return AppError("NOT_FOUND", "That notification does not exist.", 404)


# ---------- creating ----------


def _external_channel(user: UserResponse | None) -> str | None:
    """Email when the account has an address, otherwise SMS; none for a closed account."""
    if user is None or user.status == "DEACTIVATED":
        return None
    if user.email:
        return "EMAIL"
    if user.phone:
        return "SMS"
    return None


def notify(
    session: Session,
    user_id: uuid.UUID,
    notification_type: str,
    payload: dict[str, Any],
    *,
    subject_id: uuid.UUID | str,
) -> int:
    """Queue `notification_type` for `user_id` about `subject_id` (a booking, payment, listing
    or host): always in-app, and also by email or SMS for the key types. Idempotent. Runs in
    the caller's transaction; returns how many rows were created."""
    now = clock.now()
    channels = ["IN_APP"]
    if notification_type in templates.KEY_TYPES:
        user = identity_service.get_users(session, [user_id]).get(user_id)
        external = _external_channel(user)
        if external == "SMS" and notification_type in templates.EMAIL_ONLY_TYPES:
            external = None
        if external is not None:
            channels.append(external)
    created = 0
    for channel in channels:
        in_app = channel == "IN_APP"
        inserted = session.scalar(
            pg_insert(Notification)
            .values(
                id=uuid.uuid4(),
                user_id=user_id,
                channel=channel,
                type=notification_type,
                payload=payload,
                status="SENT" if in_app else "QUEUED",
                attempts=0,
                next_attempt_at=now,
                dedupe_key=f"{notification_type}:{subject_id}:{user_id}:{channel}",
                created_at=now,
                sent_at=now if in_app else None,
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
            .returning(Notification.id)
        )
        created += inserted is not None
    if created:
        log.info("notification.created", type=notification_type, user_id=str(user_id))
    return created


def _title(session: Session, listing_id: uuid.UUID) -> str | None:
    card = listing_service.listing_cards(session, [listing_id]).get(listing_id)
    return card.title if card is not None else None


def _booking_payload(session: Session, booking: NoticeBooking, **extra: Any) -> dict[str, Any]:
    return {
        "booking_id": str(booking.id),
        "listing_id": str(booking.listing_id),
        "listing_title": _title(session, booking.listing_id),
        "start": booking.start_time.isoformat(),
        "end": booking.end_time.isoformat(),
        **extra,
    }


def _host_user(session: Session, listing_id: uuid.UUID) -> uuid.UUID | None:
    host_id = listing_service.host_id_of(session, listing_id)
    standing = host_service.get_standing(session, host_id) if host_id is not None else None
    return standing.user_id if standing is not None else None


def _booking(session: Session, booking_id: uuid.UUID) -> NoticeBooking | None:
    booking = booking_service.notice_bookings(session, [booking_id]).get(booking_id)
    if booking is None:
        log.warning("notification.unknown_booking", booking_id=str(booking_id))
    return booking


def booking_confirmed(session: Session, booking_id: uuid.UUID) -> None:
    """Driver: confirmed, paid, pass ready (one message for the three, DECISIONS D61).
    Host: a new booking."""
    booking = _booking(session, booking_id)
    if booking is None:
        return
    payload = _booking_payload(session, booking, amount_paise=booking.amount_paise)
    notify(session, booking.user_id, "booking_confirmed", payload, subject_id=booking.id)
    host_user = _host_user(session, booking.listing_id)
    if host_user is not None:
        notify(session, host_user, "host_new_booking", payload, subject_id=booking.id)


def booking_cancelled(
    session: Session, booking_id: uuid.UUID, *, was: str, refund_paise: int, by: str
) -> None:
    """Driver and host, for a booking that had been confirmed. A driver giving up an unpaid
    hold gets nothing: there was nothing to cancel yet."""
    if was != "CONFIRMED":
        return
    booking = _booking(session, booking_id)
    if booking is None:
        return
    payload = _booking_payload(session, booking, refund_paise=refund_paise, by=by)
    notify(session, booking.user_id, "booking_cancelled", payload, subject_id=booking.id)
    host_user = _host_user(session, booking.listing_id)
    if host_user is not None:
        notify(session, host_user, "host_booking_cancelled", payload, subject_id=booking.id)


def about_booking(
    session: Session,
    booking_id: uuid.UUID,
    notification_type: str,
    *,
    subject_id: uuid.UUID | None = None,
    **extra: Any,
) -> None:
    """A driver notification about one of their bookings (entry, completion, payment failed,
    refund, late fee). `subject_id` defaults to the booking."""
    booking = _booking(session, booking_id)
    if booking is None:
        return
    payload = _booking_payload(session, booking, **extra)
    notify(
        session, booking.user_id, notification_type, payload, subject_id=subject_id or booking.id
    )


def host_verification(
    session: Session, user_id: uuid.UUID, host_id: uuid.UUID, result: str, event_id: int
) -> None:
    """A host can be reviewed more than once, so the outbox event is the subject."""
    payload = {"host_id": str(host_id), "result": result}
    notify(session, user_id, "host_verification", payload, subject_id=f"event{event_id}")


def listing_moderated(session: Session, listing_id: uuid.UUID, action: str, event_id: int) -> None:
    host_user = _host_user(session, listing_id)
    if host_user is None:
        return
    payload = {
        "listing_id": str(listing_id),
        "listing_title": _title(session, listing_id),
        "action": action,
    }
    notify(session, host_user, "listing_moderated", payload, subject_id=f"event{event_id}")


def dispute_opened(
    session: Session,
    booking_id: uuid.UUID,
    dispute_id: uuid.UUID,
    opened_as: str,
    driver_id: uuid.UUID,
    host_user_id: uuid.UUID,
) -> None:
    """Spec 8.15: the side that opened a dispute is told it was received, the other side that
    it was opened (in-app)."""
    booking = _booking(session, booking_id)
    if booking is None:
        return
    opener, other = (
        (driver_id, host_user_id) if opened_as == "DRIVER" else (host_user_id, driver_id)
    )
    for user_id, side in ((opener, "own"), (other, "other")):
        payload = _booking_payload(
            session,
            booking,
            dispute_id=str(dispute_id),
            opened_as=opened_as,
            side=side,
            to="driver" if user_id == driver_id else "host",
        )
        notify(session, user_id, "dispute_opened", payload, subject_id=dispute_id)


def dispute_resolved(
    session: Session,
    booking_id: uuid.UUID,
    dispute_id: uuid.UUID,
    driver_id: uuid.UUID,
    host_user_id: uuid.UUID,
    **settlement: Any,
) -> None:
    """Spec 8.15: both sides learn how a dispute was settled (in-app and email)."""
    booking = _booking(session, booking_id)
    if booking is None:
        return
    for user_id, to in ((driver_id, "driver"), (host_user_id, "host")):
        payload = _booking_payload(
            session, booking, dispute_id=str(dispute_id), to=to, **settlement
        )
        notify(session, user_id, "dispute_resolved", payload, subject_id=dispute_id)


def payout_processed(
    session: Session, host_id: uuid.UUID, payout_id: uuid.UUID, net_paise: int, bookings: int
) -> None:
    """Spec 8.13: the host is told a payout was sent (in-app and email or SMS)."""
    standing = host_service.get_standing(session, host_id)
    if standing is None:
        return
    payload = {"payout_id": str(payout_id), "net_paise": net_paise, "bookings": bookings}
    notify(session, standing.user_id, "payout_processed", payload, subject_id=payout_id)


# ---------- scheduled jobs (spec 8.13) ----------


def starting_soon(session: Session) -> int:
    """Drivers whose confirmed booking starts within 30 minutes. Each booking is told once
    (the dedupe key); a booking already started is skipped."""
    now = clock.now()
    created = 0
    for booking in booking_service.starting_between(session, now, now + STARTING_SOON):
        payload = _booking_payload(session, booking)
        created += notify(
            session, booking.user_id, "booking_starting_soon", payload, subject_id=booking.id
        )
    return created


def overstays(session: Session) -> int:
    """Drivers still parked after their booking's end and grace period. Each booking is told
    once."""
    created = 0
    for booking in booking_service.overstaying(session, clock.now()):
        payload = _booking_payload(
            session,
            booking,
            grace_minutes=booking.grace_minutes,
            block_minutes=booking.block_minutes,
            fee_per_block_paise=booking.fee_per_block_paise,
        )
        created += notify(
            session, booking.user_id, "overstay_detected", payload, subject_id=booking.id
        )
    return created


def weekly_digest(session: Session) -> int:
    """Spec 8.13: each host with listings hears how the last 7 days went (bookings made,
    earnings, rating and its change). A quiet week sends nothing (DECISIONS D70). The worker
    runs this once a week; the week in the dedupe key keeps it once per week anyway."""
    end = clock.now()
    start = end - timedelta(days=7)
    year, week, _ = end.astimezone(templates.INDIA).isocalendar()
    created = 0
    host_ids = listing_service.host_ids_with_listings(session)
    for host_id, standing in host_service.get_standings(session, set(host_ids)).items():
        listings = listing_service.listing_ids_of_host(session, host_id)
        bookings = booking_service.count_paid_bookings(session, listings, start, end)
        earned = payment_service.host_figures(session, host_id, start, end).net_paise
        rating = review_service.host_rating_change(session, host_id, start)
        if not (bookings or earned or rating.new_reviews):
            continue
        payload = {
            "host_id": str(host_id),
            "bookings": bookings,
            "net_paise": earned,
            "rating": None if rating.now is None else str(rating.now),
            "rating_before": None if rating.before is None else str(rating.before),
            "new_reviews": rating.new_reviews,
        }
        created += notify(
            session,
            standing.user_id,
            "host_weekly_digest",
            payload,
            subject_id=f"{host_id}:{year}-W{week:02d}",
        )
    return created


# ---------- sending email, SMS and push (NOTIF-R1) ----------


@dataclass(frozen=True)
class _Claim:
    id: uuid.UUID
    user_id: uuid.UUID
    channel: str
    type: str
    payload: dict[str, Any]
    attempts: int
    name: str
    address: str | None


def _address(channel: str, user: UserResponse | None) -> str | None:
    if user is None or user.status == "DEACTIVATED":
        return None
    if channel == "EMAIL":
        return user.email
    if channel == "SMS":
        return user.phone
    return str(user.id)  # PUSH: the stub needs no address


def _claim(session: Session, batch: int) -> list[_Claim]:
    """Take due rows for this worker (a lease), look up where they go, and commit: messages
    are sent with no transaction open."""
    now = clock.now()
    rows = list(
        session.execute(
            select(Notification)
            .where(Notification.status == "QUEUED", Notification.next_attempt_at <= now)
            .order_by(Notification.next_attempt_at, Notification.id)
            .limit(batch)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        ).scalars()
    )
    users = identity_service.get_users(session, {row.user_id for row in rows})
    claims: list[_Claim] = []
    for row in rows:
        if row.attempts >= MAX_ATTEMPTS:  # its last lease ran out without an answer
            _give_up(row, "no_answer")
            continue
        row.attempts += 1
        row.next_attempt_at = now + SEND_LEASE
        user = users.get(row.user_id)
        claims.append(
            _Claim(
                id=row.id,
                user_id=row.user_id,
                channel=row.channel,
                type=row.type,
                payload=dict(row.payload),
                attempts=row.attempts,
                name=user.name if user is not None else "there",
                address=_address(row.channel, user),
            )
        )
    session.commit()
    return claims


def _give_up(row: Notification, error: str) -> None:
    row.status = "FAILED"
    row.last_error = error
    NOTIFICATIONS_SENT.labels(row.channel, "failed").inc()
    log.error(
        "notification.failed", id=str(row.id), channel=row.channel, type=row.type, error=error
    )


def _deliver(channels: Channels, claim: _Claim) -> str | None:
    """Send one message; returns None on success, else a short error code (never the
    message or the address)."""
    if claim.address is None:
        return "no_address"
    rendered = templates.render(claim.type, claim.payload)
    try:
        if claim.channel == "PUSH":
            channels.push.push(
                user_id=claim.user_id, title=rendered.title, body=rendered.body, purpose=claim.type
            )
        else:
            channels.messenger.send(
                OutgoingMessage(
                    channel="EMAIL" if claim.channel == "EMAIL" else "SMS",
                    to=claim.address,
                    subject=f"ParkEase: {rendered.title}",
                    body=(
                        templates.email_body(rendered, claim.name, channels.public_base_url)
                        if claim.channel == "EMAIL"
                        else templates.sms_body(rendered)
                    ),
                    purpose=f"notification.{claim.type}",
                )
            )
    except AppError as error:
        return error.code
    except Exception as error:  # a provider failing in an unexpected way is retried too
        return type(error).__name__
    return None


def _record(session: Session, claim: _Claim, error: str | None) -> None:
    row = session.get(Notification, claim.id, with_for_update=True, populate_existing=True)
    if row is None or row.status != "QUEUED":  # finished elsewhere meanwhile
        session.rollback()
        return
    now = clock.now()
    if error is None:
        row.status = "SENT"
        row.sent_at = now
        row.last_error = None
        NOTIFICATIONS_SENT.labels(row.channel, "sent").inc()
    elif error == "no_address" or row.attempts >= MAX_ATTEMPTS:
        _give_up(row, error)
    else:
        row.last_error = error
        row.next_attempt_at = now + backoff(row.attempts, base_seconds=RETRY_BASE_SECONDS)
        NOTIFICATIONS_SENT.labels(row.channel, "retry").inc()
        log.warning(
            "notification.retry",
            id=str(row.id),
            channel=row.channel,
            type=row.type,
            attempt=row.attempts,
            error=error,
        )
    session.commit()


def send_due(session: Session, channels: Channels, *, batch: int = 50) -> int:
    """The sender job: deliver due email/SMS/push notifications. Commits as it goes (claim,
    then one transaction per answer). Returns how many were sent."""
    sent = 0
    for claim in _claim(session, batch):
        error = _deliver(channels, claim)
        _record(session, claim, error)
        sent += error is None
    return sent


# ---------- reading (spec 8.13: users read and mark in-app notifications) ----------


def _response(row: Notification) -> NotificationResponse:
    rendered = templates.render(row.type, row.payload)
    booking_id = row.payload.get("booking_id")
    return NotificationResponse(
        id=row.id,
        type=row.type,
        title=rendered.title,
        body=rendered.body,
        link=rendered.link,
        booking_id=uuid.UUID(booking_id) if booking_id else None,
        read=row.read_at is not None,
        created_at=row.created_at,
        read_at=row.read_at,
    )


def _inbox(principal: Principal) -> list[ColumnElement[bool]]:
    return [Notification.user_id == principal.user_id, Notification.channel == "IN_APP"]


def _unread(session: Session, principal: Principal) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(Notification)
            .where(*_inbox(principal), Notification.read_at.is_(None))
        )
        or 0
    )


def list_mine(
    session: Session, principal: Principal, *, unread_only: bool, limit: int, offset: int
) -> NotificationPage:
    conditions = _inbox(principal)
    if unread_only:
        conditions.append(Notification.read_at.is_(None))
    rows = list(
        session.execute(
            select(Notification)
            .where(*conditions)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    total = session.scalar(select(func.count()).select_from(Notification).where(*conditions)) or 0
    page = NotificationPage(
        items=[_response(row) for row in rows],
        unread_count=_unread(session, principal),
        limit=limit,
        offset=offset,
        total=total,
    )
    session.rollback()  # read-only
    return page


def mark_read(
    session: Session, principal: Principal, notification_id: uuid.UUID
) -> NotificationResponse:
    """Idempotent: reading a read notification changes nothing. Someone else's is 404."""
    row = session.get(Notification, notification_id, with_for_update=True)
    if row is None or row.user_id != principal.user_id or row.channel != "IN_APP":
        raise _not_found()
    if row.read_at is None:
        row.read_at = clock.now()
        row.status = "READ"
    response = _response(row)
    session.commit()
    return response


def mark_all_read(session: Session, principal: Principal) -> int:
    marked = session.scalars(
        update(Notification)
        .where(*_inbox(principal), Notification.read_at.is_(None))
        .values(read_at=clock.now(), status="READ")
        .returning(Notification.id)
    ).all()
    session.commit()
    return len(marked)
