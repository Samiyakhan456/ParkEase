"""Booking service (spec 8.6, 10): the only code that changes booking lifecycle state
(BOOK-R1).

Creating a booking is one transaction (spec 10):
  1. validate the request and claim its `Idempotency-Key`;
  2. lock the listing row FOR SHARE (bookings run side by side; capacity, deactivation and
     availability changes wait);
  3. expire the listing's lapsed holds that overlap the window, so a stale hold never blocks a
     booking (AVAIL-R4), and read which capacity slots are busy;
  4. insert the booking on the first free slot inside a SAVEPOINT; the exclusion constraint
     `bookings_no_overlap` refuses a slot taken meanwhile (SQLSTATE 23P01), and the next slot
     is tried. No slot: `409 NO_AVAILABILITY` and a `BOOKING_CONFLICT` analytics event;
  5. have the Payment module open the booking's payment (`CREATED`, through the
     `open_payment` function its router passes in: Booking never imports Payment; the
     booking was inserted with the payment's id already set), write the history row, audit
     row and `booking.created` event, store the response with the key, commit.
Correctness rests on the constraint alone (AVAIL-R1/R3, BOOK-R5).

A new booking holds its space for `reservation_ttl_minutes` while the driver pays. The Payment
module then calls `confirm_from_payment` (PENDING -> CONFIRMED; a booking whose hold already
expired is revived if a space is still free, DECISIONS D47) or `fail_from_payment`
(PENDING -> FAILED, which frees the space at once).
"""

import uuid
from collections.abc import Collection
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol, cast

from psycopg import errors as pg_errors
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import analytics, audit, clock, idempotency, outbox
from app.core.after_commit import after_commit
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal
from app.core.errors import AppError
from app.core.idempotency import IdempotencyCache
from app.core.locks import Locks
from app.core.logging import get_logger
from app.core.metrics import BOOKINGS, OVERSTAYS
from app.core.platform_config import DEFAULTS, Policies, load_policies
from app.modules.availability import service as availability_service
from app.modules.availability.schemas import AvailabilityResponse, ClosedReason, TimeWindow
from app.modules.availability.service import HeldWindow, Interval
from app.modules.booking import pricing
from app.modules.booking.models import HOLDING_STATUSES, Booking, BookingStatusHistory
from app.modules.booking.schemas import (
    AdminBooking,
    AdminBookingDetail,
    AdminBookingPage,
    BookingListing,
    BookingPage,
    BookingResponse,
    BookingStatus,
    CancellationTerms,
    CancelledBooking,
    CreateBookingRequest,
    HostBookingPage,
    HostBookingResponse,
    OverstayTerms,
    PriceBreakdown,
    QuoteRequest,
    QuoteResponse,
    StatusChange,
)
from app.modules.host import service as host_service
from app.modules.listing import service as listing_service
from app.modules.listing.schemas import BookingType, ListingCard, VehicleType
from app.modules.listing.service import BookableSpot

log = get_logger("app.booking")

# Outbox topics: booking.created, then booking.<status> for every transition (ids only).
BOOKING_CREATED = "booking.created"
BOOKING_CANCELLED = "booking.cancelled"  # carries refund_paise, which the Payment module pays
BOOKING_CONFIRMED = "booking.confirmed"  # Access issues the QR pass
BOOKING_CHECKED_IN = "booking.checked_in"  # the driver entered
BOOKING_COMPLETED = "booking.completed"  # carries late_fee_paise; Payment releases the earnings
BOOKING_NO_SHOW = "booking.no_show"  # the pass expired unused; Payment releases (D75)
NEVER_CONFIRMED = frozenset({"PENDING", "FAILED", "EXPIRED"})
IDEMPOTENCY_SCOPE = "booking.create"
# booking_lock:{spotId} (spec 13): long enough for a reservation's transaction, short enough
# that a crashed request frees the spot quickly. After the wait, a request goes ahead without
# the lock and the exclusion constraint decides, as it always does.
BOOKING_LOCK_LEASE_SECONDS = 5.0
BOOKING_LOCK_WAIT_SECONDS = 2.0
SNAPSHOT_VERSION = 1
AVAILABILITY_HORIZON = timedelta(days=14)
MAX_FREE_WINDOWS = 5
MAX_AVAILABILITY_WINDOW = timedelta(days=400)

# BOOK-R8: the only allowed lifecycle transitions (spec 8.6). Terminal states have none.
TRANSITIONS: dict[str, frozenset[str]] = {
    "PENDING": frozenset({"CONFIRMED", "FAILED", "EXPIRED", "CANCELLED"}),
    "CONFIRMED": frozenset({"CHECKED_IN", "CANCELLED"}),
    "CHECKED_IN": frozenset({"COMPLETED"}),
    "COMPLETED": frozenset(),
    "CANCELLED": frozenset(),
    "EXPIRED": frozenset(),
    "FAILED": frozenset(),
}
CANCELLABLE = frozenset(status for status, targets in TRANSITIONS.items() if "CANCELLED" in targets)
# The one exception to the table (DECISIONS D47): a payment that arrives after the hold
# expired revives the booking if a space is still free. Only `confirm_from_payment` uses it.
REVIVAL = ("EXPIRED", "CONFIRMED")
PAID_STATUSES = frozenset({"CONFIRMED", "CHECKED_IN", "COMPLETED"})

ConfirmOutcome = Literal["confirmed", "already_confirmed", "revived", "not_available"]


class PaymentOpener(Protocol):
    """The Payment module's `open_booking_payment`, passed in by the router (spec 10 step 5).
    It creates the payment row with the id the booking already carries."""

    def __call__(
        self,
        session: Session,
        *,
        payment_id: uuid.UUID,
        booking_id: uuid.UUID,
        user_id: uuid.UUID,
        amount_paise: int,
        currency: str,
    ) -> None: ...


@dataclass(frozen=True)
class PaymentTerms:
    """What the Payment module needs to know about a booking."""

    booking_id: uuid.UUID
    user_id: uuid.UUID
    listing_id: uuid.UUID
    host_id: uuid.UUID
    status: str
    amount_paise: int
    currency: str
    commission_bps: int
    reserved_until: datetime | None
    payment_id: uuid.UUID | None
    # The host's share of a late fee, as agreed when the booking was made (PEN-R3).
    penalty_host_share_bps: int = DEFAULTS.penalty_host_share_bps
    # Confirmed, and its pass expired unused (D75): its earnings can be released.
    no_show: bool = False


@dataclass(frozen=True)
class AccessBooking:
    """What the Access module needs to know about a booking (spec 12)."""

    id: uuid.UUID
    user_id: uuid.UUID
    listing_id: uuid.UUID
    status: str
    start_time: datetime
    end_time: datetime
    vehicle_type: str
    entry_early_minutes: int
    exit_allowance_hours: int
    checked_in_at: datetime | None
    checked_out_at: datetime | None
    late_minutes: Decimal
    late_fee_paise: int
    qr_credential_id: uuid.UUID | None

    @property
    def entry_opens(self) -> datetime:
        return self.start_time - timedelta(minutes=self.entry_early_minutes)


@dataclass(frozen=True)
class NoticeBooking:
    """What the Notification module needs to know about a booking (spec 8.13)."""

    id: uuid.UUID
    user_id: uuid.UUID
    listing_id: uuid.UUID
    status: str
    start_time: datetime
    end_time: datetime
    amount_paise: int
    late_fee_paise: int
    grace_minutes: int
    block_minutes: int
    fee_per_block_paise: int


@dataclass(frozen=True)
class CreatedBooking:
    """The response to send: the stored one when `replayed` (same key, same body)."""

    status_code: int
    body: dict[str, Any]
    replayed: bool


# ---------- errors ----------


def _not_found() -> AppError:
    return AppError("NOT_FOUND", "That booking does not exist.", 404)


def _not_bookable() -> AppError:
    return AppError("NOT_FOUND", "This space is not taking bookings.", 404)


_UNAVAILABLE_MESSAGES: dict[str, str] = {
    "FULL": "No free space for the selected time. Try other times or a nearby space.",
    "OUTSIDE_HOURS": "The space is closed for part of the selected time. Check its opening hours.",
    "BLOCKED": "The host has blocked part of the selected time. Try other times.",
}


def _no_availability(reason: ClosedReason) -> AppError:
    return AppError("NO_AVAILABILITY", _UNAVAILABLE_MESSAGES[reason], 409, {"reason": reason})


def _invalid_transition(status: str, target: str) -> AppError:
    return AppError(
        "INVALID_TRANSITION",
        f"A {status.lower().replace('_', ' ')} booking cannot become "
        f"{target.lower().replace('_', ' ')}.",
        409,
        {"status": status, "to": target},
    )


# ---------- inventory queries ----------


def _overlaps(start: datetime, end: datetime) -> ColumnElement[bool]:
    """Served by the GiST index `bookings_spot_time_idx`."""
    period = func.tstzrange(Booking.start_time, Booking.end_time, "[)")
    return cast(ColumnElement[bool], period.op("&&")(func.tstzrange(start, end, "[)")))


def _holds_inventory(now: datetime) -> ColumnElement[bool]:
    """Inventory-holding, ignoring PENDING holds that lapsed but are not marked EXPIRED yet
    (AVAIL-R4)."""
    return and_(
        Booking.status.in_(HOLDING_STATUSES),
        or_(
            Booking.status != "PENDING",
            Booking.reserved_until.is_(None),
            Booking.reserved_until > now,
        ),
    )


def _busy_slots(
    session: Session, spot_id: uuid.UUID, start: datetime, end: datetime, now: datetime
) -> set[int]:
    rows = session.execute(
        select(Booking.slot_index)
        .distinct()
        .where(Booking.spot_id == spot_id, _overlaps(start, end), _holds_inventory(now))
    ).scalars()
    return set(rows)


def _free_slots(capacity: int, busy: set[int]) -> int:
    return capacity - len({slot for slot in busy if slot <= capacity})


# ---------- snapshot and responses ----------


def _snapshot(
    spot: BookableSpot, booking_type: str, price: pricing.Price, policies: Policies, now: datetime
) -> dict[str, Any]:
    """Everything a booking's money and rules depend on, frozen at booking time (LIST-R5,
    BOOK-R7)."""
    return {
        "version": SNAPSHOT_VERSION,
        "currency": spot.currency,
        "booking_type": booking_type,
        "rates": dict(spot.rates),
        "unit": price.unit,
        "units": price.units,
        "unit_price_paise": price.unit_price_paise,
        "amount_paise": price.amount_paise,
        "commission_bps": (
            spot.commission_bps
            if spot.commission_bps is not None
            else policies.commission_bps_default
        ),
        "cancellation_policy": policies.cancellation_policy.model_dump(),
        "penalty_policy": policies.penalty_policy.model_dump(),
        "penalty_host_share_bps": policies.penalty_host_share_bps,
        "entry_early_minutes": policies.entry_early_minutes,
        "exit_allowance_hours": policies.exit_allowance_hours,
        "reservation_ttl_minutes": policies.reservation_ttl_minutes,
        "priced_at": now.isoformat(),
    }


def _cancellation_terms(policy: dict[str, Any], start: datetime) -> CancellationTerms:
    return CancellationTerms(
        full_refund_until=start - timedelta(hours=int(policy["full_refund_hours_before"])),
        partial_refund_bps=int(policy["partial_refund_bps"]),
        no_refund_from=start,
    )


def _overstay_terms(policy: dict[str, Any]) -> OverstayTerms:
    return OverstayTerms(
        grace_minutes=int(policy["grace_minutes"]),
        block_minutes=int(policy["block_minutes"]),
        fee_per_block_paise=int(policy["fee_per_block_paise"]),
    )


def refund_for(booking: Booking, now: datetime, *, full: bool = False) -> int:
    """BOOK-R7: what cancelling at `now` refunds under the booking's snapshotted policy. An
    unpaid (PENDING) booking refunds nothing; `full` is for cancellations by the host."""
    if booking.status != "CONFIRMED":
        return 0
    if full:
        return booking.amount_paise
    policy = booking.pricing_snapshot["cancellation_policy"]
    if now <= booking.start_time - timedelta(hours=int(policy["full_refund_hours_before"])):
        return booking.amount_paise
    if now < booking.start_time:
        return booking.amount_paise * int(policy["partial_refund_bps"]) // 10_000
    return 0


def _listing(card: ListingCard | None, spot_id: uuid.UUID) -> BookingListing:
    if card is None:  # listings are never deleted while bookings refer to them
        raise RuntimeError(f"booking refers to a missing listing {spot_id}")
    return BookingListing(
        id=card.id,
        title=card.title,
        formatted_address=card.formatted_address,
        latitude=card.latitude,
        longitude=card.longitude,
        photo_url=card.photo_url,
    )


def _price(snapshot: dict[str, Any]) -> PriceBreakdown:
    return PriceBreakdown(
        units=int(snapshot["units"]),
        unit=snapshot["unit"],
        unit_price_paise=int(snapshot["unit_price_paise"]),
        amount_paise=int(snapshot["amount_paise"]),
        currency=str(snapshot["currency"]),
    )


def _response(booking: Booking, card: ListingCard | None, now: datetime) -> BookingResponse:
    snapshot = booking.pricing_snapshot
    return BookingResponse(
        id=booking.id,
        listing=_listing(card, booking.spot_id),
        slot_index=booking.slot_index,
        booking_type=cast(BookingType, booking.booking_type),
        start_time=booking.start_time,
        end_time=booking.end_time,
        vehicle_type=cast(VehicleType, booking.vehicle_type),
        status=cast(BookingStatus, booking.status),
        price=_price(snapshot),
        reserved_until=booking.reserved_until if booking.status == "PENDING" else None,
        cancellation=_cancellation_terms(snapshot["cancellation_policy"], booking.start_time),
        overstay=_overstay_terms(snapshot["penalty_policy"]),
        refund_if_cancelled_paise=(
            refund_for(booking, now) if booking.status in CANCELLABLE else None
        ),
        payment_id=booking.payment_intent_id,
        checked_in_at=booking.checked_in_at,
        checked_out_at=booking.checked_out_at,
        late_fee_paise=booking.late_fee_paise,
        cancel_reason=booking.cancel_reason,
        cancelled_at=booking.cancelled_at,
        created_at=booking.created_at,
        updated_at=booking.updated_at,
    )


def _responses(session: Session, bookings: list[Booking]) -> list[BookingResponse]:
    cards = listing_service.listing_cards(session, {booking.spot_id for booking in bookings})
    now = clock.now()
    return [_response(booking, cards.get(booking.spot_id), now) for booking in bookings]


def _admin_bookings(session: Session, bookings: list[Booking]) -> list[AdminBooking]:
    return [
        AdminBooking(**response.model_dump(), user_id=booking.user_id)
        for booking, response in zip(bookings, _responses(session, bookings), strict=True)
    ]


def admin_list(
    session: Session,
    status: BookingStatus | None,
    user_id: uuid.UUID | None,
    listing_id: uuid.UUID | None,
    start: datetime | None,
    end: datetime | None,
    limit: int,
    offset: int,
) -> AdminBookingPage:
    """ADMIN-F4: bookings by status, driver, listing and start time, latest start first."""
    conditions: list[ColumnElement[bool]] = []
    if status is not None:
        conditions.append(Booking.status == status)
    if user_id is not None:
        conditions.append(Booking.user_id == user_id)
    if listing_id is not None:
        conditions.append(Booking.spot_id == listing_id)
    if start is not None:
        conditions.append(Booking.start_time >= start)
    if end is not None:
        conditions.append(Booking.start_time < end)
    total = session.scalar(select(func.count()).select_from(Booking).where(*conditions)) or 0
    bookings = list(
        session.execute(
            select(Booking)
            .where(*conditions)
            .order_by(Booking.start_time.desc(), Booking.id)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    return AdminBookingPage(
        items=_admin_bookings(session, bookings), limit=limit, offset=offset, total=total
    )


def admin_get(session: Session, booking_id: uuid.UUID) -> AdminBookingDetail:
    """ADMIN-F4: one booking and every status change it went through."""
    booking = session.get(Booking, booking_id)
    if booking is None:
        raise _not_found()
    history = session.execute(
        select(BookingStatusHistory)
        .where(BookingStatusHistory.booking_id == booking_id)
        .order_by(BookingStatusHistory.id)
    ).scalars()
    return AdminBookingDetail(
        **_admin_bookings(session, [booking])[0].model_dump(),
        history=[
            StatusChange(
                from_status=cast(BookingStatus | None, row.from_status),
                to_status=cast(BookingStatus, row.to_status),
                actor=row.actor,
                reason=row.reason,
                request_id=row.request_id,
                at=row.created_at,
            )
            for row in history
        ],
    )


# ---------- the lifecycle (BOOK-R8/R9) ----------


def transition(
    session: Session,
    booking: Booking,
    target: BookingStatus,
    *,
    actor: str,
    reason: str | None = None,
    meta: RequestMeta = audit.SYSTEM,
    principal: Principal | None = None,
    capability: Capability = Capability.BOOK_AND_PAY,
    event: dict[str, Any] | None = None,
    revival: bool = False,
) -> None:
    """Move `booking` (locked by the caller) to `target` if the table allows it, with its
    history row, outbox event and, when a person acts, an audit row. Runs in the caller's
    transaction. Other modules reach it only through named operations
    (`confirm_from_payment`, `fail_from_payment`; Access in Gate 6). `revival` allows the
    single exception, EXPIRED -> CONFIRMED (D47)."""
    current = booking.status
    allowed = target in TRANSITIONS[current] or (revival and (current, target) == REVIVAL)
    if not allowed:
        raise _invalid_transition(current, target)
    now = clock.now()
    booking.status = target
    if target == "CANCELLED":
        booking.cancelled_at = now
        booking.cancel_reason = reason
    session.add(
        BookingStatusHistory(
            booking_id=booking.id,
            from_status=current,
            to_status=target,
            actor=actor,
            reason=reason,
            request_id=meta.request_id,
            created_at=now,
        )
    )
    session.flush()
    payload = {
        "booking_id": str(booking.id),
        "listing_id": str(booking.spot_id),
        "user_id": str(booking.user_id),
        "from": current,
        **(event or {}),
    }
    outbox.publish(session, f"booking.{target.lower()}", payload)
    after_commit(session, BOOKINGS.labels(target.lower()).inc)  # spec 16.4, counted once kept
    if principal is not None:
        audit.record(
            session,
            action=f"booking.{target.lower()}",
            entity_type="booking",
            entity_id=booking.id,
            actor_id=principal.user_id,
            actor_role=principal.role_for(capability),
            meta=meta,
            before={"status": current},
            after={"status": target, **(event or {}), "reason": reason},
        )


def _expire_lapsed_holds(
    session: Session, spot_id: uuid.UUID, start: datetime, end: datetime, now: datetime
) -> None:
    """AVAIL-R4 at request time: lapsed holds in the window give up their slots now."""
    lapsed = session.execute(
        select(Booking)
        .where(
            Booking.spot_id == spot_id,
            Booking.status == "PENDING",
            Booking.reserved_until <= now,
            _overlaps(start, end),
        )
        .order_by(Booking.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars()
    for booking in lapsed:
        transition(session, booking, "EXPIRED", actor="system", reason="hold_expired")


# ---------- quotes (BOOK-F3) ----------


def _check_vehicle(spot: BookableSpot, vehicle_type: str | None) -> None:
    if vehicle_type is not None and vehicle_type not in spot.vehicle_types:
        raise AppError(
            "VALIDATION_ERROR",
            f"This space does not take a {vehicle_type.lower()}.",
            422,
            {"supported_vehicle_types": sorted(spot.vehicle_types)},
        )


def _rate(spot: BookableSpot, booking_type: str) -> int:
    rate = spot.rates.get(booking_type)
    if rate is None:
        raise AppError(
            "VALIDATION_ERROR",
            f"This space does not offer {booking_type.lower()} bookings.",
            422,
            {"booking_types": sorted(spot.rates)},
        )
    return rate


def quote(session: Session, principal: Principal | None, data: QuoteRequest) -> QuoteResponse:
    """The price of a window, whether it is free now, and the terms that would apply. Nothing
    is reserved."""
    now = clock.now()
    pricing.check_window(data.start_time, data.end_time, now)
    spot = listing_service.bookable_spot(session, data.listing_id, principal)
    _check_vehicle(spot, data.vehicle_type)
    price = pricing.price(
        data.booking_type, data.start_time, data.end_time, _rate(spot, data.booking_type)
    )
    policies = load_policies(session)
    closed = availability_service.closed_reason(session, spot.id, data.start_time, data.end_time)
    free = _free_slots(
        spot.capacity, _busy_slots(session, spot.id, data.start_time, data.end_time, now)
    )
    reason: ClosedReason | None = closed or ("FULL" if free <= 0 else None)
    session.rollback()  # read-only
    return QuoteResponse(
        listing_id=spot.id,
        booking_type=data.booking_type,
        start_time=data.start_time,
        end_time=data.end_time,
        price=PriceBreakdown(
            units=price.units,
            unit=price.unit,
            unit_price_paise=price.unit_price_paise,
            amount_paise=price.amount_paise,
            currency=spot.currency,
        ),
        available=reason is None,
        free_slots=0 if closed else max(free, 0),
        reason=reason,
        cancellation=_cancellation_terms(
            policies.cancellation_policy.model_dump(), data.start_time
        ),
        overstay=_overstay_terms(policies.penalty_policy.model_dump()),
        hold_minutes=policies.reservation_ttl_minutes,
    )


# ---------- creation (BOOK-F1/F4, spec 10) ----------


def _is_exclusion_violation(error: IntegrityError) -> bool:
    return isinstance(error.orig, pg_errors.ExclusionViolation)


def create_booking(
    session: Session,
    principal: Principal,
    data: CreateBookingRequest,
    idempotency_key: str | None,
    meta: RequestMeta,
    *,
    open_payment: PaymentOpener,
    search_session: str | None = None,
    locks: Locks | None = None,
    idempotency_cache: IdempotencyCache | None = None,
) -> CreatedBooking:
    """BOOK-F1: hold a slot. `locks` and `idempotency_cache` are the Redis helpers of spec 13
    (`booking_lock:{spotId}`, `idempotency:{key}`); without them, or Redis, the outcome is the
    same: the idempotency table and the exclusion constraint decide."""
    key = idempotency.check_key(idempotency_key)
    scope = f"{IDEMPOTENCY_SCOPE}:{principal.user_id}"
    stored = idempotency.begin(
        session,
        scope,
        key,
        idempotency.fingerprint(data.model_dump(mode="json")),
        cache=idempotency_cache,
    )
    if stored is not None:
        session.rollback()
        return CreatedBooking(stored.status_code, stored.body, replayed=True)
    with ExitStack() as held:
        if locks is not None:  # requests for one spot take turns here, not in PostgreSQL
            held.enter_context(
                locks.hold(
                    f"booking_lock:{data.listing_id}",
                    lease_seconds=BOOKING_LOCK_LEASE_SECONDS,
                    wait_seconds=BOOKING_LOCK_WAIT_SECONDS,
                )
            )
        try:
            booking, card = _reserve(session, principal, data, meta, open_payment)
        except AppError as error:
            session.rollback()  # nothing was reserved, and the key is released for a retry
            if error.code == "NO_AVAILABILITY":
                analytics.record(
                    session,
                    analytics.BOOKING_CONFLICT,
                    user_id=principal.user_id,
                    payload={"listing_id": str(data.listing_id), **error.details},
                )
                session.commit()
            raise
        body = _response(booking, card, clock.now()).model_dump(mode="json")
        idempotency.finish(session, scope, key, 201, body, cache=idempotency_cache)
        analytics.record(
            session,
            analytics.BOOKING_CREATED,
            user_id=principal.user_id,
            session_id=analytics.clean_session_id(search_session),
            payload={"booking_id": str(booking.id), "listing_id": str(data.listing_id)},
        )
        session.commit()
    BOOKINGS.labels("created").inc()
    log.info(
        "booking.created",
        booking_id=str(booking.id),
        listing_id=str(booking.spot_id),
        slot_index=booking.slot_index,
    )
    return CreatedBooking(201, body, replayed=False)


def _reserve(
    session: Session,
    principal: Principal,
    data: CreateBookingRequest,
    meta: RequestMeta,
    open_payment: PaymentOpener,
) -> tuple[Booking, ListingCard | None]:
    now = clock.now()
    pricing.check_window(data.start_time, data.end_time, now)
    spot = listing_service.lock_for_booking(session, data.listing_id)  # FOR SHARE
    if spot is None or not spot.live:  # LIST-R2/R3
        raise _not_bookable()
    if spot.host_user_id == principal.user_id:
        raise AppError(
            "FORBIDDEN",
            "You cannot book your own space. Block the time in its availability instead.",
            403,
        )
    _check_vehicle(spot, data.vehicle_type)
    price = pricing.price(
        data.booking_type, data.start_time, data.end_time, _rate(spot, data.booking_type)
    )
    closed = availability_service.closed_reason(session, spot.id, data.start_time, data.end_time)
    if closed is not None:  # AVAIL-R2
        raise _no_availability(closed)
    policies = load_policies(session)
    _expire_lapsed_holds(session, spot.id, data.start_time, data.end_time, now)
    busy = _busy_slots(session, spot.id, data.start_time, data.end_time, now)
    snapshot = _snapshot(spot, data.booking_type, price, policies, now)
    payment_id = uuid.uuid4()  # set in the INSERT, not by an UPDATE afterwards (D48)
    booking: Booking | None = None
    for slot in range(1, spot.capacity + 1):
        if slot in busy:
            continue
        candidate = Booking(
            id=uuid.uuid4(),
            user_id=principal.user_id,
            spot_id=spot.id,
            slot_index=slot,
            booking_type=data.booking_type,
            start_time=data.start_time,
            end_time=data.end_time,
            status="PENDING",
            vehicle_type=data.vehicle_type,
            amount_paise=price.amount_paise,
            pricing_snapshot=snapshot,
            payment_intent_id=payment_id,
            reserved_until=now + timedelta(minutes=policies.reservation_ttl_minutes),
            created_at=now,
            updated_at=now,
        )
        try:
            with session.begin_nested():  # SAVEPOINT: a taken slot only undoes this insert
                session.add(candidate)
                session.flush()
        except IntegrityError as error:
            if not _is_exclusion_violation(error):
                raise
            continue
        booking = candidate
        break
    if booking is None:
        raise _no_availability("FULL")
    open_payment(
        session,
        payment_id=payment_id,
        booking_id=booking.id,
        user_id=principal.user_id,
        amount_paise=booking.amount_paise,
        currency=spot.currency,
    )
    session.add(
        BookingStatusHistory(
            booking_id=booking.id,
            from_status=None,
            to_status="PENDING",
            actor="driver",
            request_id=meta.request_id,
            created_at=now,
        )
    )
    audit.record(
        session,
        action=BOOKING_CREATED,
        entity_type="booking",
        entity_id=booking.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.BOOK_AND_PAY),
        meta=meta,
        before=None,
        after={
            "status": "PENDING",
            "listing_id": str(spot.id),
            "slot_index": booking.slot_index,
            "amount_paise": booking.amount_paise,
        },
    )
    outbox.publish(
        session,
        BOOKING_CREATED,
        {
            "booking_id": str(booking.id),
            "listing_id": str(spot.id),
            "user_id": str(principal.user_id),
            "start": booking.start_time.isoformat(),
            "end": booking.end_time.isoformat(),
        },
    )
    session.flush()
    return booking, listing_service.listing_cards(session, [spot.id]).get(spot.id)


# ---------- reading (BOOK-F7/F8/F9) ----------


def _visible_booking(
    session: Session, principal: Principal, booking_id: uuid.UUID, *, lock: bool = False
) -> Booking:
    """The caller's own booking, or any booking for an admin; 404 otherwise."""
    booking = session.get(Booking, booking_id, with_for_update=lock, populate_existing=lock)
    if booking is None:
        raise _not_found()
    if booking.user_id != principal.user_id and not principal.can(Capability.ADMINISTER):
        raise _not_found()
    return booking


def get_booking(session: Session, principal: Principal, booking_id: uuid.UUID) -> BookingResponse:
    booking = _visible_booking(session, principal, booking_id)
    return _responses(session, [booking])[0]


def list_my_bookings(
    session: Session,
    principal: Principal,
    status: BookingStatus | None,
    limit: int,
    offset: int,
) -> BookingPage:
    conditions: list[ColumnElement[bool]] = [Booking.user_id == principal.user_id]
    if status is not None:
        conditions.append(Booking.status == status)
    bookings = list(
        session.execute(
            select(Booking)
            .where(*conditions)
            .order_by(Booking.created_at.desc(), Booking.id)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    total = session.scalar(select(func.count()).select_from(Booking).where(*conditions)) or 0
    return BookingPage(items=_responses(session, bookings), limit=limit, offset=offset, total=total)


def list_host_bookings(
    session: Session,
    principal: Principal,
    status: BookingStatus | None,
    listing_id: uuid.UUID | None,
    limit: int,
    offset: int,
) -> HostBookingPage:
    """Bookings of the caller's listings, latest start first."""
    standing = host_service.get_standing_for_user(session, principal.user_id)
    listing_ids = (
        [] if standing is None else listing_service.listing_ids_of_host(session, standing.host_id)
    )
    if listing_id is not None:
        listing_ids = [found for found in listing_ids if found == listing_id]
    if not listing_ids:
        return HostBookingPage(items=[], limit=limit, offset=offset, total=0)
    conditions: list[ColumnElement[bool]] = [Booking.spot_id.in_(listing_ids)]
    if status is not None:
        conditions.append(Booking.status == status)
    bookings = list(
        session.execute(
            select(Booking)
            .where(*conditions)
            .order_by(Booking.start_time.desc(), Booking.id)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    total = session.scalar(select(func.count()).select_from(Booking).where(*conditions)) or 0
    cards = listing_service.listing_cards(session, {booking.spot_id for booking in bookings})
    return HostBookingPage(
        items=[
            HostBookingResponse(
                id=booking.id,
                listing_id=booking.spot_id,
                listing_title=_listing(cards.get(booking.spot_id), booking.spot_id).title,
                slot_index=booking.slot_index,
                booking_type=cast(BookingType, booking.booking_type),
                start_time=booking.start_time,
                end_time=booking.end_time,
                vehicle_type=cast(VehicleType, booking.vehicle_type),
                status=cast(BookingStatus, booking.status),
                amount_paise=booking.amount_paise,
                currency=str(booking.pricing_snapshot["currency"]),
                created_at=booking.created_at,
            )
            for booking in bookings
        ],
        limit=limit,
        offset=offset,
        total=total,
    )


# ---------- cancellation (BOOK-F6, BOOK-R7) ----------


def cancel_booking(
    session: Session,
    principal: Principal,
    booking_id: uuid.UUID,
    reason: str | None,
    meta: RequestMeta,
) -> CancelledBooking:
    """The driver cancels their own booking; an admin may cancel any, with a reason. The
    refund follows the booking's snapshotted policy; the Payment module pays it when it sees
    the `booking.cancelled` event."""
    booking = _visible_booking(session, principal, booking_id, lock=True)
    by_admin = booking.user_id != principal.user_id
    if by_admin and not reason:
        raise AppError(
            "VALIDATION_ERROR", "Give a reason when cancelling someone else's booking.", 422
        )
    if booking.status not in CANCELLABLE:
        raise _invalid_transition(booking.status, "CANCELLED")
    refund = refund_for(booking, clock.now())
    transition(
        session,
        booking,
        "CANCELLED",
        actor="admin" if by_admin else "driver",
        reason=reason,
        meta=meta,
        principal=principal,
        capability=Capability.ADMINISTER if by_admin else Capability.BOOK_AND_PAY,
        event={"refund_paise": refund, "by": "admin" if by_admin else "driver"},
    )
    response = _responses(session, [booking])[0]
    session.commit()
    log.info("booking.cancelled", booking_id=str(booking.id), by_admin=by_admin)
    return CancelledBooking(**response.model_dump(), refund_paise=refund)


def cancel_for_listing(session: Session, listing_id: uuid.UUID) -> int:
    """LIST-R4 `cancel_existing`: cancel the listing's bookings that have not checked in, with
    a full refund. Runs in an outbox handler's transaction; idempotent."""
    bookings = session.execute(
        select(Booking)
        .where(Booking.spot_id == listing_id, Booking.status.in_(sorted(CANCELLABLE)))
        .order_by(Booking.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars()
    now = clock.now()
    count = 0
    for booking in bookings:
        refund = refund_for(booking, now, full=True)
        transition(
            session,
            booking,
            "CANCELLED",
            actor="host",
            reason="listing_deactivated",
            event={"refund_paise": refund, "by": "host"},
        )
        count += 1
    if count:
        log.info("booking.cancelled_for_listing", listing_id=str(listing_id), count=count)
    return count


# ---------- payments (BOOK-F5, BOOK-R4/R6; called by the Payment module) ----------


def payment_terms(session: Session, booking_id: uuid.UUID) -> PaymentTerms:
    booking = session.get(Booking, booking_id)
    if booking is None:
        raise _not_found()
    host_id = listing_service.host_id_of(session, booking.spot_id)
    if host_id is None:  # listings are never deleted while bookings refer to them
        raise RuntimeError(f"booking {booking_id} refers to a missing listing")
    snapshot = booking.pricing_snapshot
    return PaymentTerms(
        booking_id=booking.id,
        user_id=booking.user_id,
        listing_id=booking.spot_id,
        host_id=host_id,
        status=booking.status,
        amount_paise=booking.amount_paise,
        currency=str(snapshot["currency"]),
        commission_bps=int(snapshot["commission_bps"]),
        reserved_until=booking.reserved_until,
        payment_id=booking.payment_intent_id,
        penalty_host_share_bps=int(
            snapshot.get("penalty_host_share_bps", DEFAULTS.penalty_host_share_bps)
        ),
        no_show=booking.status == "CONFIRMED" and booking.no_show_at is not None,
    )


def confirm_from_payment(
    session: Session, booking_id: uuid.UUID, payment_id: uuid.UUID
) -> ConfirmOutcome:
    """The booking's payment succeeded (spec 11.3). Idempotent, in the caller's transaction:
    PENDING -> CONFIRMED (even if its hold lapsed a moment ago: nobody else can have its space
    until it is marked EXPIRED); already confirmed -> nothing; EXPIRED -> revived on a free
    space if there is one (D47). Otherwise `not_available`, and the Payment module refunds in
    full (spec 9.1)."""
    booking = session.get(Booking, booking_id, with_for_update=True, populate_existing=True)
    if booking is None:
        raise _not_found()
    if booking.payment_intent_id != payment_id:
        return "not_available"
    if booking.status in PAID_STATUSES:
        return "already_confirmed"
    if booking.status == "PENDING":
        transition(session, booking, "CONFIRMED", actor="payment", reason="payment_received")
        log.info("booking.confirmed", booking_id=str(booking.id))
        return "confirmed"
    if booking.status == "EXPIRED" and _revive(session, booking):
        log.info("booking.revived", booking_id=str(booking.id), slot_index=booking.slot_index)
        return "revived"
    log.info("booking.paid_but_unavailable", booking_id=str(booking.id), status=booking.status)
    return "not_available"


def _revive(session: Session, booking: Booking) -> bool:
    """Re-reserve the same window for an expired booking whose payment arrived late: its own
    space if it is still free, else any free one. Same rules as a new booking (spec 10), except
    that a window that has started may be revived as long as it has not ended."""
    now = clock.now()
    if booking.end_time <= now:
        return False
    spot = listing_service.lock_for_booking(session, booking.spot_id)  # FOR SHARE
    if spot is None or not spot.live:
        return False
    if availability_service.closed_reason(session, spot.id, booking.start_time, booking.end_time):
        return False
    _expire_lapsed_holds(session, spot.id, booking.start_time, booking.end_time, now)
    busy = _busy_slots(session, spot.id, booking.start_time, booking.end_time, now)
    order = [
        booking.slot_index,
        *(s for s in range(1, spot.capacity + 1) if s != booking.slot_index),
    ]
    for slot in order:
        if slot in busy or slot > spot.capacity:
            continue
        try:
            with session.begin_nested():  # a slot taken meanwhile only undoes this attempt
                booking.slot_index = slot
                transition(
                    session,
                    booking,
                    "CONFIRMED",
                    actor="payment",
                    reason="late_payment",
                    revival=True,
                    event={"revived": True},
                )
        except IntegrityError as error:
            if not _is_exclusion_violation(error):
                raise
            continue
        return True
    return False


def fail_from_payment(session: Session, booking_id: uuid.UUID) -> bool:
    """The booking's payment failed: PENDING -> FAILED, which frees its space at once
    (spec 9.1, BOOK-R6). Idempotent; a booking that is no longer PENDING is left alone."""
    booking = session.get(Booking, booking_id, with_for_update=True, populate_existing=True)
    if booking is None:
        raise _not_found()
    if booking.status != "PENDING":
        return False
    transition(session, booking, "FAILED", actor="payment", reason="payment_failed")
    return True


# ---------- entry and exit (spec 9.2, 9.3, 12.2; called by the Access module) ----------


def _access_view(booking: Booking) -> AccessBooking:
    snapshot = booking.pricing_snapshot
    return AccessBooking(
        id=booking.id,
        user_id=booking.user_id,
        listing_id=booking.spot_id,
        status=booking.status,
        start_time=booking.start_time,
        end_time=booking.end_time,
        vehicle_type=booking.vehicle_type,
        # Bookings made before Gate 6 have no access terms in their snapshot: the defaults.
        entry_early_minutes=int(snapshot.get("entry_early_minutes", DEFAULTS.entry_early_minutes)),
        exit_allowance_hours=int(
            snapshot.get("exit_allowance_hours", DEFAULTS.exit_allowance_hours)
        ),
        checked_in_at=booking.checked_in_at,
        checked_out_at=booking.checked_out_at,
        late_minutes=booking.late_minutes,
        late_fee_paise=booking.late_fee_paise,
        qr_credential_id=booking.qr_credential_id,
    )


def _locked(session: Session, booking_id: uuid.UUID) -> Booking:
    booking = session.get(Booking, booking_id, with_for_update=True, populate_existing=True)
    if booking is None:
        raise _not_found()
    return booking


def access_booking(
    session: Session, booking_id: uuid.UUID, *, lock: bool = False
) -> AccessBooking | None:
    """The booking as Access sees it; `lock` takes the row lock that serialises scans of one
    booking (spec 12.2 step 6)."""
    booking = session.get(Booking, booking_id, with_for_update=lock, populate_existing=lock)
    return None if booking is None else _access_view(booking)


def link_qr_credential(session: Session, booking_id: uuid.UUID, credential_id: uuid.UUID) -> None:
    """Record the booking's QR pass (bookings.qr_credential_id), in the caller's
    transaction."""
    booking = session.get(Booking, booking_id)
    if booking is None:
        raise _not_found()
    booking.qr_credential_id = credential_id


def check_in(
    session: Session,
    booking_id: uuid.UUID,
    *,
    actor: str,
    meta: RequestMeta = audit.SYSTEM,
    principal: Principal | None = None,
    capability: Capability = Capability.BOOK_AND_PAY,
    reason: str | None = None,
) -> AccessBooking:
    """CONFIRMED -> CHECKED_IN at server time (spec 9.2 step 7), in the caller's transaction.
    The caller has checked the credential and the entry window."""
    booking = _locked(session, booking_id)
    now = clock.now()
    transition(
        session,
        booking,
        "CHECKED_IN",
        actor=actor,
        reason=reason,
        meta=meta,
        principal=principal,
        capability=capability,
        event={"checked_in_at": now.isoformat()},
    )
    booking.checked_in_at = now
    return _access_view(booking)


def complete(
    session: Session,
    booking_id: uuid.UUID,
    *,
    actor: str,
    meta: RequestMeta = audit.SYSTEM,
    principal: Principal | None = None,
    capability: Capability = Capability.BOOK_AND_PAY,
    reason: str | None = None,
    without_check_in: bool = False,
) -> AccessBooking:
    """CHECKED_IN -> COMPLETED at server time with the overstay fee from the booking's own
    penalty policy (spec 9.3, 8.10; PEN-R1, PEN-R3), in the caller's transaction. The fee is
    collected afterwards from the `booking.completed` event (PEN-R7, Gate 7).
    `without_check_in` is the manual-override exit of a booking that never checked in
    (QR-R7): it passes through CHECKED_IN, so the history shows both steps (DECISIONS D57)."""
    booking = _locked(session, booking_id)
    now = clock.now()
    if without_check_in and booking.status == "CONFIRMED":
        transition(
            session,
            booking,
            "CHECKED_IN",
            actor=actor,
            reason=reason or "override_exit_without_entry",
            meta=meta,
            principal=principal,
            capability=capability,
            event={"checked_in_at": now.isoformat(), "without_check_in": True},
        )
        booking.checked_in_at = now
    policy = booking.pricing_snapshot["penalty_policy"]
    late = pricing.overstay(
        booking.end_time,
        now,
        grace_minutes=int(policy["grace_minutes"]),
        block_minutes=int(policy["block_minutes"]),
        fee_per_block_paise=int(policy["fee_per_block_paise"]),
    )
    if booking.status != "CHECKED_IN":
        raise _invalid_transition(booking.status, "COMPLETED")
    booking.checked_out_at = now
    booking.late_minutes = late.late_minutes
    booking.late_fee_paise = late.fee_paise
    if late.late_minutes > 0:  # spec 16.4: overstays, counted once the exit is committed
        after_commit(session, OVERSTAYS.inc)
    transition(
        session,
        booking,
        "COMPLETED",
        actor=actor,
        reason=reason,
        meta=meta,
        principal=principal,
        capability=capability,
        event={
            "checked_out_at": now.isoformat(),
            "late_minutes": str(late.late_minutes),
            "late_fee_paise": late.fee_paise,
            "penalty_host_share_bps": booking.pricing_snapshot.get("penalty_host_share_bps"),
        },
    )
    return _access_view(booking)


# ---------- reservation expiry (BOOK-F10, AVAIL-R4) ----------


def mark_no_shows(session: Session, *, batch: int = 200) -> int:
    """DECISIONS D75: confirmed bookings whose pass expired unused (the end time plus the
    booking's own exit allowance) are marked once and announced (`booking.no_show`), so the
    Payment module can release the host's earnings. The status stays CONFIRMED. Several
    workers never take the same rows. Runs in the caller's transaction."""
    now = clock.now()
    allowance = func.make_interval(
        0, 0, 0, 0, Booking.pricing_snapshot["exit_allowance_hours"].as_integer()
    )
    unused = session.execute(
        select(Booking)
        .where(
            Booking.status == "CONFIRMED",
            Booking.no_show_at.is_(None),
            Booking.end_time <= now,  # the partial index; then each booking's own allowance
            Booking.end_time
            + func.coalesce(allowance, timedelta(hours=DEFAULTS.exit_allowance_hours))
            <= now,
        )
        .order_by(Booking.end_time, Booking.id)
        .limit(batch)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).scalars()
    count = 0
    for booking in unused:
        booking.no_show_at = now
        outbox.publish(
            session,
            BOOKING_NO_SHOW,
            {
                "booking_id": str(booking.id),
                "listing_id": str(booking.spot_id),
                "user_id": str(booking.user_id),
            },
        )
        count += 1
    if count:
        after_commit(session, lambda: BOOKINGS.labels("no_show").inc(count))
        log.info("booking.no_shows_marked", count=count)
    return count


def expire_holds(session: Session, *, batch: int = 500) -> int:
    """Mark PENDING bookings whose hold has lapsed as EXPIRED (the worker runs this; several
    workers never take the same rows). Runs in the caller's transaction."""
    lapsed = session.execute(
        select(Booking)
        .where(Booking.status == "PENDING", Booking.reserved_until <= clock.now())
        .order_by(Booking.reserved_until, Booking.id)
        .limit(batch)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).scalars()
    count = 0
    for booking in lapsed:
        transition(session, booking, "EXPIRED", actor="system", reason="hold_expired")
        count += 1
    if count:
        log.info("booking.holds_expired", count=count)
    return count


# ---------- availability (AVAIL-F4, spec 7.4) ----------


def _full_periods(
    bookings: list[tuple[datetime, datetime]], capacity: int, start: datetime, end: datetime
) -> list[Interval]:
    """When every space is taken: a sweep over the bookings' starts and ends. Bookings on one
    slot never overlap (the constraint), so overlapping bookings occupy distinct slots."""
    events: list[tuple[datetime, int]] = []
    for booking_start, booking_end in bookings:
        clipped_start, clipped_end = max(booking_start, start), min(booking_end, end)
        if clipped_start < clipped_end:
            events += [(clipped_start, 1), (clipped_end, -1)]
    events.sort()  # at equal times, ends (-1) come before starts (+1)
    full: list[Interval] = []
    taken = 0
    full_since: datetime | None = None
    for moment, change in events:
        taken += change
        if taken >= capacity and full_since is None:
            full_since = moment
        elif taken < capacity and full_since is not None:
            full.append((full_since, moment))
            full_since = None
    return availability_service.merge(full)  # a booking ending as another starts: one period


def _next_free_windows(
    session: Session, spot: BookableSpot, start: datetime, now: datetime
) -> list[TimeWindow]:
    horizon_start = max(start, now)
    horizon_end = horizon_start + AVAILABILITY_HORIZON
    open_parts = availability_service.open_intervals(session, spot.id, horizon_start, horizon_end)
    if not open_parts:
        return []
    rows = session.execute(
        select(Booking.start_time, Booking.end_time).where(
            Booking.spot_id == spot.id,
            _overlaps(horizon_start, horizon_end),
            _holds_inventory(now),
        )
    ).all()
    full = _full_periods(
        [(row[0], row[1]) for row in rows], spot.capacity, horizon_start, horizon_end
    )
    free = availability_service.subtract(open_parts, full)
    return [
        TimeWindow(start=s, end=None if e >= horizon_end else e) for s, e in free[:MAX_FREE_WINDOWS]
    ]


def availability(
    session: Session,
    principal: Principal | None,
    listing_id: uuid.UUID,
    start: datetime,
    end: datetime,
) -> AvailabilityResponse:
    if end <= start:
        raise pricing.invalid_time("The end must be later than the start.")
    if end - start > MAX_AVAILABILITY_WINDOW:
        raise pricing.invalid_time("Ask for at most 400 days at a time.")
    spot = listing_service.bookable_spot(session, listing_id, principal)
    now = clock.now()
    closed = availability_service.closed_reason(session, spot.id, start, end)
    free = _free_slots(spot.capacity, _busy_slots(session, spot.id, start, end, now))
    reason: ClosedReason | None = closed or ("FULL" if free <= 0 else None)
    windows = _next_free_windows(session, spot, start, now)
    session.rollback()  # read-only
    return AvailabilityResponse(
        listing_id=spot.id,
        start=start,
        end=end,
        timezone=str(pricing.LOCAL_TIMEZONE),
        capacity=spot.capacity,
        free_slots=0 if closed else max(free, 0),
        available=reason is None,
        reason=reason,
        next_free_windows=windows,
    )


# ---------- for other modules ----------


def _notice(booking: Booking) -> NoticeBooking:
    policy = booking.pricing_snapshot.get("penalty_policy") or DEFAULTS.penalty_policy.model_dump()
    return NoticeBooking(
        id=booking.id,
        user_id=booking.user_id,
        listing_id=booking.spot_id,
        status=booking.status,
        start_time=booking.start_time,
        end_time=booking.end_time,
        amount_paise=booking.amount_paise,
        late_fee_paise=booking.late_fee_paise,
        grace_minutes=int(policy["grace_minutes"]),
        block_minutes=int(policy["block_minutes"]),
        fee_per_block_paise=int(policy["fee_per_block_paise"]),
    )


def notice_bookings(
    session: Session, booking_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, NoticeBooking]:
    """Bookings by id, for notifications."""
    if not booking_ids:
        return {}
    bookings = session.execute(select(Booking).where(Booking.id.in_(list(booking_ids))))
    return {booking.id: _notice(booking) for booking in bookings.scalars()}


def recent_statuses(session: Session, user_id: uuid.UUID, limit: int) -> list[str]:
    """The statuses of the user's last `limit` bookings that were paid for (so not
    PENDING, EXPIRED or FAILED), newest first (the Risk module's cancellation rule)."""
    return list(
        session.execute(
            select(Booking.status)
            .where(
                Booking.user_id == user_id,
                Booking.status.in_(("CONFIRMED", "CHECKED_IN", "COMPLETED", "CANCELLED")),
            )
            .order_by(Booking.created_at.desc(), Booking.id)
            .limit(limit)
        ).scalars()
    )


def count_paid_bookings(
    session: Session, listing_ids: Collection[uuid.UUID], start: datetime, end: datetime
) -> int:
    """Bookings of the listings made in [start, end) and paid for, not cancelled (the
    weekly digest)."""
    if not listing_ids:
        return 0
    return int(
        session.scalar(
            select(func.count())
            .select_from(Booking)
            .where(
                Booking.spot_id.in_(list(listing_ids)),
                Booking.created_at >= start,
                Booking.created_at < end,
                Booking.status.in_(("CONFIRMED", "CHECKED_IN", "COMPLETED")),
            )
        )
        or 0
    )


def starting_between(
    session: Session, after: datetime, until: datetime, *, limit: int = 500
) -> list[NoticeBooking]:
    """Confirmed bookings that start in (after, until]: the "starting soon" job (spec 8.13)."""
    bookings = session.execute(
        select(Booking)
        .where(
            Booking.status == "CONFIRMED",
            Booking.start_time > after,
            Booking.start_time <= until,
        )
        .order_by(Booking.start_time, Booking.id)
        .limit(limit)
    ).scalars()
    return [_notice(booking) for booking in bookings]


def overstaying(session: Session, now: datetime, *, limit: int = 500) -> list[NoticeBooking]:
    """Checked-in bookings past their end and their grace period (`now > end + grace`, spec
    8.13), with each booking's own grace period from its snapshot (PEN-R3)."""
    grace = func.coalesce(
        Booking.pricing_snapshot["penalty_policy"]["grace_minutes"].as_integer(),
        DEFAULTS.penalty_policy.grace_minutes,
    )
    bookings = session.execute(
        select(Booking)
        .where(
            Booking.status == "CHECKED_IN",
            Booking.end_time < now,
            Booking.end_time + func.make_interval(0, 0, 0, 0, 0, grace) < now,
        )
        .order_by(Booking.end_time, Booking.id)
        .limit(limit)
    ).scalars()
    return [_notice(booking) for booking in bookings]


def holding_windows(session: Session, spot_id: uuid.UUID) -> list[HeldWindow]:
    """Current and future inventory-holding bookings of a listing (for AVAIL-R5)."""
    now = clock.now()
    rows = session.execute(
        select(Booking.id, Booking.start_time, Booking.end_time)
        .where(Booking.spot_id == spot_id, Booking.end_time > now, _holds_inventory(now))
        .order_by(Booking.start_time, Booking.id)
    ).all()
    return [HeldWindow(booking_id=row[0], start=row[1], end=row[2]) for row in rows]


def highest_booked_slot(session: Session, spot_id: uuid.UUID) -> int:
    """The highest slot held by a current or future booking, or by a car still parked after
    its end (LIST-R6); 0 when none."""
    now = clock.now()
    value = session.scalar(
        select(func.max(Booking.slot_index)).where(
            Booking.spot_id == spot_id,
            _holds_inventory(now),
            or_(Booking.end_time > now, Booking.status == "CHECKED_IN"),
        )
    )
    return int(value or 0)


def available_spot_ids(
    session: Session, capacities: dict[uuid.UUID, int], start: datetime, end: datetime
) -> set[uuid.UUID]:
    """GEO-F10: the listings (id -> capacity) that a booking for [start, end) would get a slot
    on right now: open for the whole window and with a slot free of holding bookings. The
    same rules as `create_booking`, so search and booking agree."""
    if not capacities:
        return set()
    ids = list(capacities)
    closed = availability_service.closed_spot_ids(session, ids, start, end)
    rows = session.execute(
        select(Booking.spot_id, Booking.slot_index)
        .where(Booking.spot_id.in_(ids), _overlaps(start, end), _holds_inventory(clock.now()))
        .distinct()
    ).all()
    busy: dict[uuid.UUID, set[int]] = {}
    for spot_id, slot in rows:
        busy.setdefault(spot_id, set()).add(slot)
    return {
        spot_id
        for spot_id, capacity in capacities.items()
        if spot_id not in closed and _free_slots(capacity, busy.get(spot_id, set())) > 0
    }


# ---------- metrics (spec 20.3, for the admin summary) ----------


@dataclass(frozen=True)
class DemandCounts:
    created: int  # bookings made in the period
    confirmed: int  # of those, confirmed at some point (paid)
    bookers: int  # drivers with at least one confirmed booking made in the period
    repeat_bookers: int  # of those, with two or more


def demand_counts(session: Session, start: datetime, end: datetime) -> DemandCounts:
    in_period = and_(Booking.created_at >= start, Booking.created_at < end)
    was_confirmed = Booking.id.in_(
        select(BookingStatusHistory.booking_id)
        .where(BookingStatusHistory.to_status == "CONFIRMED")
        .scalar_subquery()
    )
    created = session.scalar(select(func.count()).select_from(Booking).where(in_period)) or 0
    per_user = (
        select(Booking.user_id, func.count().label("bookings"))
        .where(in_period, was_confirmed)
        .group_by(Booking.user_id)
        .subquery()
    )
    confirmed, bookers, repeat = session.execute(
        select(
            func.coalesce(func.sum(per_user.c.bookings), 0),
            func.count(),
            func.count().filter(per_user.c.bookings >= 2),
        ).select_from(per_user)
    ).one()
    return DemandCounts(int(created), int(confirmed), int(bookers), int(repeat))
