"""Payment providers behind one interface (spec 11.1). Only the mock exists (DECISIONS D46)."""

from app.core.config import Settings
from app.modules.payment.providers.base import PaymentProvider
from app.modules.payment.providers.mock import MockProvider


def make_payment_provider(settings: Settings) -> PaymentProvider:
    return MockProvider(settings.mock_webhook_secret, penalty_fail=settings.mock_penalty_fail)
