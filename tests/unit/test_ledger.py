"""Ledger arithmetic (spec 8.12, DECISIONS D52), property-tested with Hypothesis: every event's
entries add up to exactly the money that moved, the platform's share is rounded down, and a
payment refunded in any number of parts gives back exactly its commission and exactly the
host's share, never a paisa more."""

import uuid

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.modules.payment import ledger

HOST = uuid.UUID("00000000-0000-0000-0000-000000000001")
amounts = st.integers(min_value=1, max_value=50_000_000)  # up to ₹5 lakh
rates = st.integers(min_value=0, max_value=10_000)


def total(entries: list[ledger.Entry]) -> int:
    return sum(entry.amount_paise for entry in entries)


def share(entries: list[ledger.Entry], account: str) -> int:
    return sum(entry.amount_paise for entry in entries if entry.account == account)


@given(amounts, rates)
def test_a_capture_splits_the_whole_amount(amount: int, bps: int) -> None:
    entries = ledger.capture(amount, bps, HOST)
    assert total(entries) == amount
    fee = share(entries, ledger.PLATFORM_COMMISSION)
    assert fee == amount * bps // 10_000  # rounded down: the host gets the remainder
    assert 0 <= fee <= amount
    assert share(entries, ledger.host_pending(HOST)) == amount - fee
    assert all(entry.amount_paise != 0 for entry in entries)  # the table refuses zeros


@st.composite
def refund_plans(draw: st.DrawFn) -> tuple[int, int, list[int]]:
    """A payment, its commission rate, and refunds that together stay within it."""
    amount = draw(amounts)
    bps = draw(rates)
    parts: list[int] = []
    left = amount
    for _ in range(draw(st.integers(min_value=1, max_value=8))):
        if left == 0:
            break
        part = draw(st.integers(min_value=1, max_value=left))
        parts.append(part)
        left -= part
    if draw(st.booleans()) and left:
        parts.append(left)  # refunded in full
    return amount, bps, parts


@given(refund_plans(), st.booleans())
def test_refunds_in_any_parts_give_back_exactly_what_was_taken_PAY_R5(
    plan: tuple[int, int, list[int]], completed: bool
) -> None:
    amount, bps, parts = plan
    captured = ledger.capture(amount, bps, HOST)
    fee = share(captured, ledger.PLATFORM_COMMISSION)
    host_account = ledger.host_available(HOST) if completed else ledger.host_pending(HOST)
    refunded = platform_back = host_back = 0
    for part in parts:
        entries = ledger.refund(
            amount_paise=amount,
            commission_bps=bps,
            refunded_before_paise=refunded,
            refund_paise=part,
            host_id=HOST,
            completed=completed,
        )
        assert total(entries) == -part  # exactly the money returned
        assert all(entry.amount_paise < 0 for entry in entries)
        refunded += part
        platform_back -= share(entries, ledger.PLATFORM_COMMISSION)
        host_back -= share(entries, host_account)
        # Never more back from either side than it received.
        assert 0 <= platform_back <= fee
        assert 0 <= host_back <= amount - fee
        # The platform's share of what has been refunded so far, rounded down.
        assert platform_back == fee * refunded // amount
    if refunded == amount:
        assert (platform_back, host_back) == (fee, amount - fee)


@given(amounts, rates)
def test_a_refund_beyond_the_captured_amount_is_refused_PAY_R5(amount: int, bps: int) -> None:
    for before, part in ((0, amount + 1), (amount, 1), (0, 0), (0, -5)):
        with pytest.raises(ValueError, match="captured amount"):
            ledger.refund(
                amount_paise=amount,
                commission_bps=bps,
                refunded_before_paise=before,
                refund_paise=part,
                host_id=HOST,
                completed=False,
            )


@given(amounts, rates)
def test_a_penalty_splits_the_whole_amount(amount: int, host_bps: int) -> None:
    entries = ledger.penalty(amount, host_bps, HOST)
    assert total(entries) == amount
    platform = share(entries, ledger.PLATFORM_PENALTY)
    assert platform == amount * (10_000 - host_bps) // 10_000
    assert share(entries, ledger.host_available(HOST)) == amount - platform


@given(amounts)
def test_releases_and_payouts_only_move_money_between_host_accounts(amount: int) -> None:
    released = ledger.release(amount, HOST)
    assert total(released) == 0
    assert share(released, ledger.host_available(HOST)) == amount
    paid = ledger.payout(amount, HOST)
    assert total(paid) == 0
    assert share(paid, ledger.host_paid(HOST)) == amount


def test_a_zero_commission_writes_no_zero_entry() -> None:
    assert ledger.capture(5000, 0, HOST) == [
        ledger.Entry(ledger.host_pending(HOST), "CAPTURE", 5000)
    ]
    assert ledger.release(0, HOST) == []
