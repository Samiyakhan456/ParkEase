"""The one clock (spec 6.4): all code reads the time through `now()` so tests can freeze and
advance it. Always timezone-aware UTC."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime

_frozen_at: datetime | None = None


def to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


# A request time: must carry an offset, and is converted to UTC so responses and stored
# values are always UTC whatever offset the client wrote (display converts to India time).
UtcDatetime = Annotated[AwareDatetime, AfterValidator(to_utc)]


def now() -> datetime:
    return _frozen_at if _frozen_at is not None else datetime.now(UTC)


def freeze(at: datetime) -> None:
    """Stop the clock at `at` (tests only)."""
    if at.tzinfo is None:
        raise ValueError("freeze() needs a timezone-aware datetime")
    global _frozen_at
    _frozen_at = at.astimezone(UTC)


def advance(delta: timedelta) -> None:
    """Move a frozen clock forward (tests only)."""
    if _frozen_at is None:
        raise RuntimeError("the clock is not frozen")
    freeze(_frozen_at + delta)


def unfreeze() -> None:
    global _frozen_at
    _frozen_at = None
