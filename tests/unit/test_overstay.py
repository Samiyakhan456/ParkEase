"""The overstay fee (spec 8.10, PEN-F1..F3), with the spec's own examples: grace 10 minutes,
blocks of 15 minutes, Rs 50 a block."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.modules.booking.pricing import overstay

END = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
POLICY = {"grace_minutes": 10, "block_minutes": 15, "fee_per_block_paise": 5000}


@pytest.mark.parametrize(
    ("after_end", "blocks", "fee", "minutes"),
    [
        (timedelta(minutes=-30), 0, 0, "0.00"),
        (timedelta(0), 0, 0, "0.00"),
        (timedelta(minutes=10), 0, 0, "0.00"),
        (timedelta(minutes=10, seconds=1), 1, 5000, "0.02"),
        (timedelta(minutes=25), 1, 5000, "15.00"),
        (timedelta(minutes=25, seconds=1), 2, 10000, "15.02"),
        (timedelta(minutes=26), 2, 10000, "16.00"),
        (timedelta(hours=2), 8, 40000, "110.00"),
    ],
    ids=["early", "on-time", "10m00s", "10m01s", "25m00s", "25m01s", "26m", "2h"],
)
def test_the_spec_examples_PEN_F1_F2_F3(
    after_end: timedelta, blocks: int, fee: int, minutes: str
) -> None:
    late = overstay(END, END + after_end, **POLICY)
    assert (late.blocks, late.fee_paise, late.late_minutes) == (blocks, fee, Decimal(minutes))


def test_one_microsecond_past_the_grace_period_is_a_block() -> None:
    late = overstay(END, END + timedelta(minutes=10, microseconds=1), **POLICY)
    assert late.blocks == 1


@given(
    st.integers(min_value=-10_000, max_value=10_000_000),
    st.integers(min_value=0, max_value=10_000),
)
def test_leaving_later_never_costs_less(seconds: int, extra: int) -> None:
    earlier = overstay(END, END + timedelta(seconds=seconds), **POLICY)
    later = overstay(END, END + timedelta(seconds=seconds + extra), **POLICY)
    assert later.fee_paise >= earlier.fee_paise >= 0
    assert later.fee_paise == later.blocks * POLICY["fee_per_block_paise"]


@given(
    grace=st.integers(min_value=0, max_value=120),
    block=st.integers(min_value=1, max_value=120),
    fee=st.integers(min_value=1, max_value=100_000),
    seconds=st.integers(min_value=-100_000, max_value=7_200),
)
def test_no_fee_within_the_grace_period_whatever_the_policy_PEN_F2(
    grace: int, block: int, fee: int, seconds: int
) -> None:
    """Spec 18 item 6: zero within grace, for any policy, and one block right after it."""
    within = min(seconds, grace * 60)
    late = overstay(
        END,
        END + timedelta(seconds=within),
        grace_minutes=grace,
        block_minutes=block,
        fee_per_block_paise=fee,
    )
    assert (late.blocks, late.fee_paise) == (0, 0)
    just_after = overstay(
        END,
        END + timedelta(minutes=grace, seconds=1),
        grace_minutes=grace,
        block_minutes=block,
        fee_per_block_paise=fee,
    )
    assert (just_after.blocks, just_after.fee_paise) == (1, fee)
