"""The mock payment provider (spec 11.2), the default in development and tests.

It keeps no state: an intent's transaction id is derived from its idempotency key, so asking
twice gives the same intent, and refunds and saved-method charges succeed at once (charges
fail when `MOCK_PENALTY_FAIL` is set). Its webhooks are signed exactly as a real provider's
would be (HMAC-SHA256 of the raw body with `MOCK_WEBHOOK_SECRET`), so the real webhook path
runs.

`MockGateway` stands in for the provider's payment page: the dev-only endpoint
`POST /api/v1/dev/mock-gateway/{provider_transaction_id}/complete` asks it to report an
outcome, and it posts the signed webhooks to ParkEase over HTTP like a provider would.
"""

import hashlib
import hmac
import json
import urllib.error
import urllib.request
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import clock
from app.modules.payment.providers.base import (
    InvalidPayload,
    InvalidSignature,
    ProviderCharge,
    ProviderError,
    ProviderEvent,
    ProviderEventType,
    ProviderIntent,
    ProviderRefund,
)

SIGNATURE_HEADER = "X-Mock-Signature"
WEBHOOK_PATH = "/api/v1/webhooks/payments/mock"
CHECKOUT_PATH = "/checkout.html"

MockOutcome = Literal["success", "failure", "duplicate", "out_of_order"]


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class MockWebhookBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=100)
    type: ProviderEventType
    transaction_id: str = Field(min_length=1, max_length=100)
    amount_paise: int = Field(gt=0)
    currency: str = Field(min_length=3, max_length=3)
    created_at: datetime
    failure_reason: str | None = Field(default=None, max_length=100)


class MockProvider:
    name = "mock"

    def __init__(self, webhook_secret: str, *, penalty_fail: bool = False) -> None:
        self._secret = webhook_secret.encode()
        self.penalty_fail = penalty_fail

    # ---------- PaymentProvider ----------

    def create_intent(
        self,
        *,
        amount_paise: int,
        currency: str,
        reference: str,
        idempotency_key: str,
        metadata: dict[str, str],
    ) -> ProviderIntent:
        return ProviderIntent(
            provider_transaction_id=f"mock_txn_{_digest(idempotency_key)[:24]}",
            checkout_url=f"{CHECKOUT_PATH}?booking={reference}",
        )

    def verify_webhook(self, *, headers: Mapping[str, str], body: bytes) -> ProviderEvent:
        given = next(
            (value for name, value in headers.items() if name.lower() == SIGNATURE_HEADER.lower()),
            None,
        )
        if given is None or not hmac.compare_digest(self.sign(body), given):
            raise InvalidSignature
        try:
            event = MockWebhookBody.model_validate_json(body)
        except ValidationError as error:
            raise InvalidPayload(str(error.error_count())) from None
        return ProviderEvent(
            provider_event_id=event.id,
            provider_transaction_id=event.transaction_id,
            type=event.type,
            amount_paise=event.amount_paise,
            currency=event.currency,
            occurred_at=event.created_at,
            failure_reason=event.failure_reason,
            payload=event.model_dump(mode="json"),
        )

    def refund(
        self, *, provider_transaction_id: str, amount_paise: int, idempotency_key: str
    ) -> ProviderRefund:
        return ProviderRefund(provider_refund_id=f"mock_rfnd_{_digest(idempotency_key)[:24]}")

    def charge_saved_method(
        self,
        *,
        user_id: uuid.UUID,
        amount_paise: int,
        currency: str,
        reference: str,
        idempotency_key: str,
    ) -> ProviderCharge:
        transaction_id = f"mock_chrg_{_digest(idempotency_key)[:24]}"
        if self.penalty_fail:
            return ProviderCharge(transaction_id, "failed", "card_declined")
        return ProviderCharge(transaction_id, "captured")

    # ---------- signing ----------

    def sign(self, body: bytes) -> str:
        return "sha256=" + hmac.new(self._secret, body, hashlib.sha256).hexdigest()

    def event_body(
        self,
        event_type: ProviderEventType,
        *,
        provider_transaction_id: str,
        amount_paise: int,
        currency: str,
        event_id: str | None = None,
        failure_reason: str | None = None,
    ) -> bytes:
        body = MockWebhookBody(
            id=event_id or f"evt_mock_{uuid.uuid4().hex}",
            type=event_type,
            transaction_id=provider_transaction_id,
            amount_paise=amount_paise,
            currency=currency,
            created_at=clock.now(),
            failure_reason=failure_reason,
        )
        return json.dumps(body.model_dump(mode="json"), separators=(",", ":")).encode()


# ---------- the dev-only gateway ----------


class WebhookSender(Protocol):
    def post(self, path: str, body: bytes, headers: dict[str, str]) -> int:
        """POST to ParkEase; return the HTTP status."""
        ...


class HttpWebhookSender:
    """Posts to the API over HTTP (`INTERNAL_API_URL`), as a provider would."""

    def __init__(self, base_url: str, timeout: float = 15.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def post(self, path: str, body: bytes, headers: dict[str, str]) -> int:
        request = urllib.request.Request(  # noqa: S310 (INTERNAL_API_URL is configuration)
            self._base_url + path,
            data=body,
            headers={**headers, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                return int(response.status)
        except urllib.error.HTTPError as error:
            return int(error.code)
        except (urllib.error.URLError, TimeoutError) as error:
            raise ProviderError(f"could not reach {self._base_url}") from error


@dataclass(frozen=True)
class Delivery:
    event_id: str
    type: ProviderEventType
    status_code: int


class MockGateway:
    """Reports a payment outcome to ParkEase through signed webhooks (spec 11.2):
    success (captured; authorized then captured under authorize_then_capture), failure,
    duplicate (each success event twice) and out_of_order (captured, then authorized)."""

    def __init__(self, provider: MockProvider, sender: WebhookSender, policy: str) -> None:
        self._provider = provider
        self._sender = sender
        self._policy = policy

    def _types(self, outcome: MockOutcome) -> list[ProviderEventType]:
        success: list[ProviderEventType] = (
            ["authorized", "captured"] if self._policy == "authorize_then_capture" else ["captured"]
        )
        if outcome == "failure":
            return ["failed"]
        if outcome == "out_of_order":
            return ["captured", "authorized"]
        return success

    def complete(
        self,
        *,
        provider_transaction_id: str,
        amount_paise: int,
        currency: str,
        outcome: MockOutcome,
    ) -> list[Delivery]:
        deliveries: list[Delivery] = []
        for event_type in self._types(outcome):
            event_id = f"evt_mock_{uuid.uuid4().hex}"
            body = self._provider.event_body(
                event_type,
                provider_transaction_id=provider_transaction_id,
                amount_paise=amount_paise,
                currency=currency,
                event_id=event_id,
                failure_reason="card_declined" if event_type == "failed" else None,
            )
            headers = {SIGNATURE_HEADER: self._provider.sign(body)}
            for _ in range(2 if outcome == "duplicate" else 1):
                status = self._sender.post(WEBHOOK_PATH, body, headers)
                deliveries.append(Delivery(event_id, event_type, status))
        return deliveries
