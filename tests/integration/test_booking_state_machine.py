"""The booking lifecycle (spec 8.6, mandatory test 2): every (from, to) pair of the seven
statuses. Allowed pairs move the booking and write history and an event; every other pair
raises INVALID_TRANSITION and changes nothing."""

import itertools
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import AppError
from app.core.outbox import OutboxEvent
from app.modules.booking import service as booking_service
from app.modules.booking.models import BOOKING_STATUSES, Booking, BookingStatusHistory
from tests.factories import create_user, insert_booking, insert_host, insert_listing

# The table in spec 8.6, written out independently of the code.
ALLOWED = {
    ("PENDING", "CONFIRMED"),
    ("PENDING", "FAILED"),
    ("PENDING", "EXPIRED"),
    ("PENDING", "CANCELLED"),
    ("CONFIRMED", "CHECKED_IN"),
    ("CONFIRMED", "CANCELLED"),
    ("CHECKED_IN", "COMPLETED"),
}
TERMINAL = {"COMPLETED", "CANCELLED", "EXPIRED", "FAILED"}
PAIRS = list(itertools.product(sorted(BOOKING_STATUSES), repeat=2))


def test_the_code_table_is_the_spec_table_BOOK_R8() -> None:
    assert len(BOOKING_STATUSES) == 7
    in_code = {
        (source, target)
        for source, targets in booking_service.TRANSITIONS.items()
        for target in targets
    }
    assert in_code == ALLOWED
    assert {status for status, targets in booking_service.TRANSITIONS.items() if not targets} == (
        TERMINAL
    )
    assert set(booking_service.CANCELLABLE) == {"PENDING", "CONFIRMED"}


@pytest.mark.parametrize(("source", "target"), PAIRS, ids=[f"{a}->{b}" for a, b in PAIRS])
def test_every_status_pair_BOOK_R8(
    session_factory: sessionmaker[Session], frozen_clock: datetime, source: str, target: str
) -> None:
    spot = insert_listing(session_factory, insert_host(session_factory), 19.06, 72.83)
    start = frozen_clock + timedelta(days=1)
    booking_id = insert_booking(
        session_factory,
        spot,
        create_user(session_factory),
        start,
        start + timedelta(hours=1),
        status=source,
        reserved_until=frozen_clock + timedelta(minutes=10) if source == "PENDING" else None,
    )
    with session_factory() as session:
        booking = session.get(Booking, booking_id, with_for_update=True)
        assert booking is not None
        if (source, target) in ALLOWED:
            booking_service.transition(
                session,
                booking,
                target,  # type: ignore[arg-type]
                actor="system",
                reason="state machine test",
            )
            session.commit()
        else:
            with pytest.raises(AppError) as error:
                booking_service.transition(session, booking, target, actor="system")  # type: ignore[arg-type]
            assert error.value.code == "INVALID_TRANSITION"
            assert error.value.status_code == 409
            assert error.value.details == {"status": source, "to": target}
            session.rollback()

    allowed = (source, target) in ALLOWED
    with session_factory() as session:
        stored = session.get(Booking, booking_id)
        assert stored is not None
        assert stored.status == (target if allowed else source)
        assert (stored.cancelled_at is not None) == (allowed and target == "CANCELLED")
        moves = session.execute(
            select(BookingStatusHistory.from_status, BookingStatusHistory.to_status).where(
                BookingStatusHistory.booking_id == booking_id
            )
        ).all()
        topics = session.execute(select(OutboxEvent.topic)).scalars().all()
    assert [tuple(move) for move in moves] == ([(source, target)] if allowed else [])
    assert topics == ([f"booking.{target.lower()}"] if allowed else [])


def test_a_released_booking_frees_its_slot_at_once(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    """The exclusion constraint covers only PENDING, CONFIRMED and CHECKED_IN (spec 10): a
    failed, expired or cancelled booking can sit under a new one on the same slot."""
    spot = insert_listing(session_factory, insert_host(session_factory), 19.06, 72.83)
    user = create_user(session_factory)
    start = frozen_clock + timedelta(days=1)
    end = start + timedelta(hours=1)
    for released in ("FAILED", "EXPIRED", "CANCELLED", "COMPLETED"):
        insert_booking(session_factory, spot, user, start, end, status=released)
    insert_booking(session_factory, spot, user, start, end, status="CONFIRMED")
    with pytest.raises(Exception, match="bookings_no_overlap"):
        insert_booking(session_factory, spot, user, start, end, status="PENDING")
    with session_factory() as session:
        assert booking_service.highest_booked_slot(session, spot) == 1
        assert session.scalar(select(func.count()).select_from(Booking)) == 5


def test_late_payment_is_the_only_way_back_from_expired_D47(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    """`revival=True` (used only by `confirm_from_payment`) allows EXPIRED -> CONFIRMED and
    nothing else the table forbids."""
    spot = insert_listing(session_factory, insert_host(session_factory), 19.06, 72.83)
    user = create_user(session_factory)
    start = frozen_clock + timedelta(days=1)
    refused = [pair for pair in PAIRS if pair not in ALLOWED and pair != ("EXPIRED", "CONFIRMED")]
    for index, (source, target) in enumerate([("EXPIRED", "CONFIRMED"), *refused]):
        begins = start + timedelta(hours=2 * index)  # separate windows: no slot clashes
        booking_id = insert_booking(
            session_factory, spot, user, begins, begins + timedelta(hours=1), status=source
        )
        with session_factory() as session:
            booking = session.get(Booking, booking_id, with_for_update=True)
            assert booking is not None
            if (source, target) == ("EXPIRED", "CONFIRMED"):
                booking_service.transition(
                    session, booking, "CONFIRMED", actor="payment", revival=True
                )
                session.commit()
                assert booking.status == "CONFIRMED"
                continue
            with pytest.raises(AppError) as error:
                booking_service.transition(
                    session,
                    booking,
                    target,  # type: ignore[arg-type]
                    actor="payment",
                    revival=True,
                )
            assert error.value.code == "INVALID_TRANSITION", (source, target)
