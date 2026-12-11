"""Payment request and response models (spec 8.7). Money is integer paise."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.payment.providers.mock import MockOutcome

PaymentStatus = Literal[
    "CREATED",
    "PENDING",
    "AUTHORIZED",
    "CAPTURED",
    "FAILED",
    "REFUNDED",
    "PARTIALLY_REFUNDED",
    "WAIVED",
]
# A late fee as the driver and admins see it (PEN-F7): still owed while it is being charged or
# retried (spec 8.10's PENDING_COLLECTION), collected, or waived by an admin.
CollectionStatus = Literal["PENDING_COLLECTION", "COLLECTED", "WAIVED"]
PaymentType = Literal["BOOKING", "PENALTY", "REFUND"]


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateIntentRequest(_WriteModel):
    booking_id: uuid.UUID


class PaymentIntentResponse(BaseModel):
    """PAY-F1/F2: how to pay a booking."""

    payment_id: uuid.UUID
    booking_id: uuid.UUID
    status: PaymentStatus
    amount_paise: int
    currency: str
    provider: str
    provider_transaction_id: str | None
    checkout_url: str | None = Field(description="Where to pay")
    reserved_until: datetime | None = Field(description="The booking's hold ends then")
    mock_gateway: bool = Field(
        description="The development mock gateway is on: pay through "
        "POST /dev/mock-gateway/{provider_transaction_id}/complete"
    )


class PaymentResponse(BaseModel):
    id: uuid.UUID
    booking_id: uuid.UUID
    payment_type: PaymentType
    status: PaymentStatus
    amount_paise: int
    currency: str
    provider: str
    original_payment_id: uuid.UUID | None = Field(description="Refunds: the payment returned")
    refunded_paise: int = Field(description="Payments: how much has been refunded so far")
    reason: str | None = Field(description="Refunds: why; waived late fees: the admin's reason")
    failure_reason: str | None
    collection_status: CollectionStatus | None = Field(
        None, description="Late fees (PENALTY): whether the fee is still owed"
    )
    retry_count: int = Field(0, description="Late fees and refunds: attempts made so far")
    next_retry_at: datetime | None = Field(
        None, description="Late fees: when the next attempt is due (null: none scheduled)"
    )
    created_at: datetime
    updated_at: datetime


class PaymentPage(BaseModel):
    items: list[PaymentResponse]
    limit: int
    offset: int
    total: int


class AdminRefundRequest(_WriteModel):
    amount_paise: int = Field(gt=0, description="At most what is still unrefunded")
    reason: str = Field(min_length=3, max_length=300)


class PenaltyResponse(PaymentResponse):
    """A late fee in the admin queue (spec 11.5)."""

    user_id: uuid.UUID
    needs_attention: bool = Field(
        description="Every automatic attempt failed: an admin should retry it or waive it"
    )


class PenaltyPage(BaseModel):
    items: list[PenaltyResponse]
    limit: int
    offset: int
    total: int


class WaivePenaltyRequest(_WriteModel):
    reason: str = Field(min_length=3, max_length=300)


class WebhookResponse(BaseModel):
    status: Literal["applied", "duplicate", "ignored"] = Field(
        description="ignored: stored, but it changed nothing (out of order or mismatched)"
    )


class MockGatewayDelivery(BaseModel):
    event_id: str
    type: str
    status_code: int = Field(description="What the webhook endpoint answered")


class MockGatewayResponse(BaseModel):
    outcome: MockOutcome
    deliveries: list[MockGatewayDelivery]


class AdminPayment(PaymentResponse):
    user_id: uuid.UUID
    provider_transaction_id: str | None


class AdminPaymentPage(BaseModel):
    items: list[AdminPayment]
    limit: int
    offset: int
    total: int


class PaymentEventView(BaseModel):
    event_type: str
    from_status: str | None
    to_status: str | None
    anomaly: str | None
    at: datetime


class LedgerEntryView(BaseModel):
    account: str
    entry_type: str
    amount_paise: int
    ref: str | None
    at: datetime


class AdminPaymentDetail(AdminPayment):
    """ADMIN-F5: a payment, its history and its ledger entries."""

    events: list[PaymentEventView]
    ledger: list[LedgerEntryView]
