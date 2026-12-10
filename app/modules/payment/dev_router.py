"""Dev-only mock gateway (spec 11.2). Included only when ENV is not production and
PAYMENT_PROVIDER=mock (`Settings.mock_gateway_enabled`): it plays the provider's payment page
and posts signed webhooks back to ParkEase over HTTP."""

from typing import Annotated, cast

from fastapi import APIRouter, Query, Request

from app.core.deps import SessionDep, SettingsDep
from app.modules.payment import service
from app.modules.payment.providers.mock import MockGateway, MockOutcome, MockProvider, WebhookSender
from app.modules.payment.schemas import MockGatewayResponse

router = APIRouter()


@router.post(
    "/dev/mock-gateway/{provider_transaction_id}/complete",
    response_model=MockGatewayResponse,
    summary="Development only: report a mock payment's outcome through signed webhooks",
)
def complete_mock_payment(
    provider_transaction_id: str,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    outcome: Annotated[MockOutcome, Query()] = "success",
) -> MockGatewayResponse:
    gateway = MockGateway(
        cast(MockProvider, request.app.state.payment_provider),
        cast(WebhookSender, request.app.state.webhook_sender),
        settings.payment_policy,
    )
    return service.complete_mock_payment(session, gateway, provider_transaction_id, outcome)
