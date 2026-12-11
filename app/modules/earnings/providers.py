"""Payout providers behind one interface (spec 8.12; rule 4 of 6.2). Only the mock exists:
it succeeds at once (spec 17) unless told to fail. A real provider would read the host's bank
account through the Host service; the mock needs none (DECISIONS D68)."""

import hashlib
import uuid
from dataclasses import dataclass
from typing import Protocol

from app.core.config import Settings


@dataclass(frozen=True)
class Transfer:
    reference: str


class PayoutError(Exception):
    """The provider refused or could not be reached; `reason` is safe to store and show."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class PayoutProvider(Protocol):
    def transfer(self, *, host_id: uuid.UUID, amount_paise: int, idempotency_key: str) -> Transfer:
        """Send `amount_paise` to the host. The same key returns the same transfer."""
        ...


class MockPayoutProvider:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.transfers: dict[str, Transfer] = {}

    def transfer(self, *, host_id: uuid.UUID, amount_paise: int, idempotency_key: str) -> Transfer:
        if self.fail:
            raise PayoutError("mock_payout_failed")
        digest = hashlib.sha256(idempotency_key.encode()).hexdigest()[:20]
        return self.transfers.setdefault(idempotency_key, Transfer(f"mock_po_{digest}"))


def make_payout_provider(settings: Settings) -> PayoutProvider:
    return MockPayoutProvider(fail=settings.mock_payout_fail)
