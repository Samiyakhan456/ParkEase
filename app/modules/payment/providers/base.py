"""The payment provider interface (spec 11.1, 6.2 rule 4). Business code sees only this; the
provider is chosen by `PAYMENT_PROVIDER`.

Providers are called outside database transactions (spec 16.2): a slow or failing provider
never holds a lock, and its result is applied in a new transaction.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

ProviderEventType = Literal["authorized", "captured", "failed", "refunded"]


class InvalidSignature(Exception):
    """The webhook's signature does not match its body (PAY-R1)."""


class InvalidPayload(Exception):
    """A correctly signed webhook whose body is not a valid event."""


class ProviderError(Exception):
    """The provider could not be reached or refused the call; the caller may retry."""


@dataclass(frozen=True)
class ProviderIntent:
    provider_transaction_id: str
    checkout_url: str  # where the driver pays


@dataclass(frozen=True)
class ProviderEvent:
    """A verified webhook, normalised (spec 11.3 step 2)."""

    provider_event_id: str
    provider_transaction_id: str
    type: ProviderEventType
    amount_paise: int
    currency: str
    occurred_at: datetime
    failure_reason: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)  # stored as raw_payload


@dataclass(frozen=True)
class ProviderRefund:
    provider_refund_id: str


@dataclass(frozen=True)
class ProviderCharge:
    provider_transaction_id: str
    status: Literal["captured", "failed"]
    failure_reason: str | None = None


class PaymentProvider(Protocol):
    name: str

    def create_intent(
        self,
        *,
        amount_paise: int,
        currency: str,
        reference: str,
        idempotency_key: str,
        metadata: dict[str, str],
    ) -> ProviderIntent:
        """Start a payment. The same `idempotency_key` returns the same intent."""
        ...

    def verify_webhook(self, *, headers: Mapping[str, str], body: bytes) -> ProviderEvent:
        """Check the signature over the raw body (raises InvalidSignature) and parse it
        (raises InvalidPayload)."""
        ...

    def refund(
        self, *, provider_transaction_id: str, amount_paise: int, idempotency_key: str
    ) -> ProviderRefund:
        """Return money to the payer; raises ProviderError. The same key refunds once."""
        ...

    def charge_saved_method(
        self,
        *,
        user_id: uuid.UUID,
        amount_paise: int,
        currency: str,
        reference: str,
        idempotency_key: str,
    ) -> ProviderCharge:
        """Charge the payer's saved method (penalties, Gate 7)."""
        ...
