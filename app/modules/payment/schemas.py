"""Payment request and response models (spec 8.7). Money is integer paise."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.payment.providers.mock import MockOutcome

PaymentStatus = Literal[
    "CREATED", "PENDING", "AUTHORIZED", "CAPTURED", "FAILED", "REFUNDED", "PARTIALLY_REFUNDED"
]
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
    reason: str | None = Field(description="Refunds: why")
    failure_reason: str | None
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
