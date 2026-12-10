"""Availability service (spec 8.5): the only code that changes `availability_rules` and
`availability_blocks`.

A listing is open for [start, end) when its weekly opening hours cover the whole window (a
listing without rules is open around the clock) and no block intersects it (spec 7.4). The
Booking module combines this with its free slots.

AVAIL-R5: hours and blocks cannot change under existing bookings. A change locks the listing
row FOR UPDATE, so it waits for bookings in flight (which hold the row FOR SHARE, spec 10)
and then sees them; the bookings it must respect are read through a `HoldingReader` that the
router passes in from the Booking module (DECISIONS D33).
"""

import uuid
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.orm import Session

from app.core import audit, clock, outbox
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal
from app.core.errors import AppError
from app.core.logging import get_logger
from app.modules.availability.models import DEFAULT_TIMEZONE, AvailabilityBlock, AvailabilityRule
from app.modules.availability.schemas import (
    BlockPage,
    BlockRequest,
    BlockResponse,
    ClosedReason,
    PutRulesRequest,
    Rule,
    RulesResponse,
    clock_time,
    minutes,
)
from app.modules.listing import service as listing_service

log = get_logger("app.availability")

TIMEZONE = ZoneInfo(DEFAULT_TIMEZONE)
AVAILABILITY_CHANGED = "availability.changed"  # outbox topic; ids only
MAX_UPCOMING_BLOCKS = 200

Interval = tuple[datetime, datetime]


@dataclass(frozen=True)
class HeldWindow:
    """A booking that holds inventory (PENDING with a live hold, CONFIRMED, CHECKED_IN)."""

    booking_id: uuid.UUID
    start: datetime
    end: datetime


# The listing's current and future inventory-holding bookings (from the Booking module).
HoldingReader = Callable[[Session, uuid.UUID], list[HeldWindow]]


# ---------- interval arithmetic (half-open [start, end), aware datetimes) ----------


def merge(intervals: Iterable[Interval]) -> list[Interval]:
    """Sorted, non-overlapping, non-touching intervals covering the same time."""
    result: list[Interval] = []
    for start, end in sorted(intervals):
        if start >= end:
            continue
        if result and start <= result[-1][1]:
            if end > result[-1][1]:
                result[-1] = (result[-1][0], end)
        else:
            result.append((start, end))
    return result


def subtract(intervals: Iterable[Interval], holes: Iterable[Interval]) -> list[Interval]:
    """The parts of `intervals` outside every hole."""
    merged_holes = merge(holes)
    result: list[Interval] = []
    for start, end in merge(intervals):
        cursor = start
        for hole_start, hole_end in merged_holes:
            if hole_end <= cursor or hole_start >= end:
                continue
            if hole_start > cursor:
                result.append((cursor, hole_start))
            cursor = max(cursor, hole_end)
            if cursor >= end:
                break
        if cursor < end:
            result.append((cursor, end))
    return result


def covers(intervals: Iterable[Interval], start: datetime, end: datetime) -> bool:
    return any(s <= start and end <= e for s, e in merge(intervals))


@dataclass(frozen=True)
class WeeklyHours:
    """Opening hours: (day_of_week, start_minute, end_minute) periods in local time. No
    periods: open around the clock."""

    periods: tuple[tuple[int, int, int], ...] = ()
    timezone: ZoneInfo = TIMEZONE

    @property
    def always_open(self) -> bool:
        return not self.periods

    def open_intervals(self, start: datetime, end: datetime) -> list[Interval]:
        """The open parts of [start, end), in UTC."""
        if start >= end:
            return []
        if self.always_open:
            return [(start.astimezone(UTC), end.astimezone(UTC))]
        day = start.astimezone(self.timezone).date() - timedelta(days=1)
        last = end.astimezone(self.timezone).date() + timedelta(days=1)
        found: list[Interval] = []
        while day <= last:
            midnight = datetime.combine(day, time(0))
            for weekday, start_minute, end_minute in self.periods:
                if weekday != day.weekday():
                    continue
                opens = (midnight + timedelta(minutes=start_minute)).replace(tzinfo=self.timezone)
                closes = (midnight + timedelta(minutes=end_minute)).replace(tzinfo=self.timezone)
                found.append((max(opens, start).astimezone(UTC), min(closes, end).astimezone(UTC)))
            day += timedelta(days=1)
        return merge(found)

    def covers(self, start: datetime, end: datetime) -> bool:
        return covers(self.open_intervals(start, end), start, end)


# ---------- reading ----------


def _hours_of(session: Session, spot_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, WeeklyHours]:
    """Opening hours of the listings that have rules (the others are always open)."""
    if not spot_ids:
        return {}
    rows = session.execute(
        select(
            AvailabilityRule.spot_id,
            AvailabilityRule.day_of_week,
            AvailabilityRule.start_minute,
            AvailabilityRule.end_minute,
        ).where(AvailabilityRule.spot_id.in_(list(spot_ids)))
    ).all()
    periods: dict[uuid.UUID, list[tuple[int, int, int]]] = {}
    for spot_id, day, start_minute, end_minute in rows:
        periods.setdefault(spot_id, []).append((day, start_minute, end_minute))
    return {spot_id: WeeklyHours(tuple(sorted(found))) for spot_id, found in periods.items()}


def _hours(session: Session, spot_id: uuid.UUID) -> WeeklyHours:
    return _hours_of(session, [spot_id]).get(spot_id, WeeklyHours())


def _overlapping_blocks(start: datetime, end: datetime) -> Any:
    return AvailabilityBlock.period.op("&&")(func.tstzrange(start, end, "[)"))


def _blocked_ids(
    session: Session, spot_ids: Collection[uuid.UUID], start: datetime, end: datetime
) -> set[uuid.UUID]:
    if not spot_ids:
        return set()
    rows = session.execute(
        select(AvailabilityBlock.spot_id)
        .where(AvailabilityBlock.spot_id.in_(list(spot_ids)), _overlapping_blocks(start, end))
        .distinct()
    ).scalars()
    return set(rows)


def closed_reason(
    session: Session, spot_id: uuid.UUID, start: datetime, end: datetime
) -> ClosedReason | None:
    """Why [start, end) cannot be booked regardless of other bookings, or None when open."""
    if spot_id in _blocked_ids(session, [spot_id], start, end):
        return "BLOCKED"
    if not _hours(session, spot_id).covers(start, end):
        return "OUTSIDE_HOURS"
    return None


def closed_spot_ids(
    session: Session, spot_ids: Collection[uuid.UUID], start: datetime, end: datetime
) -> set[uuid.UUID]:
    """The listings among `spot_ids` that are closed for some of [start, end) (GEO-F10)."""
    closed = _blocked_ids(session, spot_ids, start, end)
    for spot_id, hours in _hours_of(session, spot_ids).items():
        if spot_id not in closed and not hours.covers(start, end):
            closed.add(spot_id)
    return closed


def open_intervals(
    session: Session, spot_id: uuid.UUID, start: datetime, end: datetime
) -> list[Interval]:
    """The parts of [start, end) inside opening hours and outside blocks."""
    blocks = session.execute(
        select(AvailabilityBlock.period).where(
            AvailabilityBlock.spot_id == spot_id, _overlapping_blocks(start, end)
        )
    ).scalars()
    holes = [(block.lower, block.upper) for block in blocks if block.lower and block.upper]
    return subtract(_hours(session, spot_id).open_intervals(start, end), holes)


# ---------- responses ----------


def _rules_response(listing_id: uuid.UUID, hours: WeeklyHours) -> RulesResponse:
    return RulesResponse(
        listing_id=listing_id,
        timezone=DEFAULT_TIMEZONE,
        always_open=hours.always_open,
        rules=[
            Rule(day_of_week=day, start=clock_time(start_minute), end=clock_time(end_minute))
            for day, start_minute, end_minute in hours.periods
        ],
    )


def _block_response(block: AvailabilityBlock) -> BlockResponse:
    if block.period.lower is None or block.period.upper is None:  # excluded by the CHECK
        raise RuntimeError("availability block without bounds")
    return BlockResponse(
        id=block.id,
        listing_id=block.spot_id,
        start=block.period.lower,
        end=block.period.upper,
        reason=block.reason,
        created_at=block.created_at,
    )


def _conflict(booking_ids: list[uuid.UUID]) -> AppError:
    count = len(booking_ids)
    bookings = "1 booking falls" if count == 1 else f"{count} bookings fall"
    return AppError(
        "AVAILABILITY_CONFLICT",
        f"{bookings} outside the new availability. Keep the hours that cover existing "
        "bookings, or wait until they end.",
        409,
        {"booking_ids": [str(booking_id) for booking_id in booking_ids]},
    )


def _record(
    session: Session,
    principal: Principal,
    listing_id: uuid.UUID,
    host_id: uuid.UUID,
    action: str,
    meta: RequestMeta,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    audit.record(
        session,
        action=action,
        entity_type="listing",
        entity_id=listing_id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.MANAGE_OWN_LISTINGS),
        meta=meta,
        before=before,
        after=after,
    )
    outbox.publish(
        session, AVAILABILITY_CHANGED, {"listing_id": str(listing_id), "host_id": str(host_id)}
    )


def _periods_document(hours: WeeklyHours) -> list[list[int]]:
    return [list(period) for period in hours.periods]


# ---------- AVAIL-F1/F2 weekly hours ----------


def get_rules(
    session: Session, principal: Principal | None, listing_id: uuid.UUID
) -> RulesResponse:
    """Opening hours of a live listing (anyone), or of the caller's own listing."""
    spot = listing_service.bookable_spot(session, listing_id, principal)
    return _rules_response(spot.id, _hours(session, spot.id))


def put_rules(
    session: Session,
    principal: Principal,
    listing_id: uuid.UUID,
    data: PutRulesRequest,
    meta: RequestMeta,
    *,
    holding: HoldingReader,
) -> RulesResponse:
    """Replace the weekly schedule (AVAIL-F2). Refused if a booking would fall outside it."""
    spot = listing_service.lock_own_listing(session, principal, listing_id)
    before = _hours(session, spot.id)
    after = WeeklyHours(
        tuple(
            sorted(
                {(rule.day_of_week, minutes(rule.start), minutes(rule.end)) for rule in data.rules}
            )
        )
    )
    if after == before:
        return _rules_response(spot.id, after)
    conflicts = [
        held.booking_id
        for held in holding(session, spot.id)
        if not after.covers(held.start, held.end)
    ]
    if conflicts:
        raise _conflict(conflicts)
    session.execute(delete(AvailabilityRule).where(AvailabilityRule.spot_id == spot.id))
    session.add_all(
        AvailabilityRule(
            spot_id=spot.id, day_of_week=day, start_minute=start_minute, end_minute=end_minute
        )
        for day, start_minute, end_minute in after.periods
    )
    session.flush()
    _record(
        session,
        principal,
        spot.id,
        spot.host_id,
        "availability.rules_replaced",
        meta,
        {"rules": _periods_document(before)},
        {"rules": _periods_document(after)},
    )
    session.commit()
    log.info("availability.rules_replaced", listing_id=str(spot.id), rules=len(after.periods))
    return _rules_response(spot.id, after)


# ---------- AVAIL-F3 blocked periods ----------


def list_blocks(
    session: Session, principal: Principal, listing_id: uuid.UUID, limit: int, offset: int
) -> BlockPage:
    """The caller's own listing's blocks that have not ended, soonest first."""
    spot = listing_service.own_listing(session, principal, listing_id)
    blocks = session.execute(
        select(AvailabilityBlock)
        .where(
            AvailabilityBlock.spot_id == spot.id,
            func.upper(AvailabilityBlock.period) > clock.now(),
        )
        .order_by(func.lower(AvailabilityBlock.period), AvailabilityBlock.id)
        .limit(limit)
        .offset(offset)
    ).scalars()
    return BlockPage(items=[_block_response(block) for block in blocks], limit=limit, offset=offset)


def add_block(
    session: Session,
    principal: Principal,
    listing_id: uuid.UUID,
    data: BlockRequest,
    meta: RequestMeta,
    *,
    holding: HoldingReader,
) -> BlockResponse:
    spot = listing_service.lock_own_listing(session, principal, listing_id)
    now = clock.now()
    if data.end <= now:
        raise AppError("INVALID_TIME_RANGE", "The block must end in the future.", 422)
    upcoming = session.scalar(
        select(func.count())
        .select_from(AvailabilityBlock)
        .where(AvailabilityBlock.spot_id == spot.id, func.upper(AvailabilityBlock.period) > now)
    )
    if (upcoming or 0) >= MAX_UPCOMING_BLOCKS:
        raise AppError(
            "VALIDATION_ERROR",
            f"A listing can have at most {MAX_UPCOMING_BLOCKS} upcoming blocks. "
            "Merge some, or remove ones you no longer need.",
            422,
        )
    conflicts = [
        held.booking_id
        for held in holding(session, spot.id)
        if held.start < data.end and data.start < held.end
    ]
    if conflicts:
        raise _conflict(conflicts)
    block = AvailabilityBlock(
        spot_id=spot.id,
        period=Range(data.start, data.end, bounds="[)"),
        reason=data.reason,
        created_at=now,
    )
    session.add(block)
    session.flush()
    _record(
        session,
        principal,
        spot.id,
        spot.host_id,
        "availability.block_added",
        meta,
        None,
        {"block_id": str(block.id), "start": data.start.isoformat(), "end": data.end.isoformat()},
    )
    session.commit()
    log.info("availability.block_added", listing_id=str(spot.id), block_id=str(block.id))
    return _block_response(block)


def delete_block(
    session: Session,
    principal: Principal,
    listing_id: uuid.UUID,
    block_id: uuid.UUID,
    meta: RequestMeta,
) -> None:
    spot = listing_service.lock_own_listing(session, principal, listing_id)
    block = session.get(AvailabilityBlock, block_id)
    if block is None or block.spot_id != spot.id:
        raise AppError("NOT_FOUND", "That block does not exist.", 404)
    removed = _block_response(block)
    session.delete(block)
    session.flush()
    _record(
        session,
        principal,
        spot.id,
        spot.host_id,
        "availability.block_removed",
        meta,
        {
            "block_id": str(block_id),
            "start": removed.start.isoformat(),
            "end": removed.end.isoformat(),
        },
        None,
    )
    session.commit()
    log.info("availability.block_removed", listing_id=str(spot.id), block_id=str(block_id))
