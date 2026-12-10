"""The mock payment provider (spec 11.2) on its own: stable intents, signatures, refunds,
saved-method charges and the HTTP sender the dev gateway uses."""

import socket
import uuid

import pytest

from app.modules.payment.providers.base import InvalidSignature, ProviderError
from app.modules.payment.providers.mock import SIGNATURE_HEADER, HttpWebhookSender, MockProvider


def test_the_same_idempotency_key_gives_the_same_intent_PAY_F2() -> None:
    provider = MockProvider("secret")
    first = provider.create_intent(
        amount_paise=5000, currency="INR", reference="b1", idempotency_key="booking:1", metadata={}
    )
    again = provider.create_intent(
        amount_paise=5000, currency="INR", reference="b1", idempotency_key="booking:1", metadata={}
    )
    other = provider.create_intent(
        amount_paise=5000, currency="INR", reference="b2", idempotency_key="booking:2", metadata={}
    )
    assert first == again
    assert first.provider_transaction_id != other.provider_transaction_id
    assert first.checkout_url == "/checkout.html?booking=b1"


def test_a_signature_only_matches_its_own_body_and_secret_PAY_R1() -> None:
    provider = MockProvider("secret")
    body = provider.event_body(
        "captured", provider_transaction_id="t", amount_paise=1, currency="INR"
    )
    event = provider.verify_webhook(
        headers={SIGNATURE_HEADER.lower(): provider.sign(body)}, body=body
    )
    assert (event.type, event.amount_paise) == ("captured", 1)
    with pytest.raises(InvalidSignature):
        MockProvider("other").verify_webhook(
            headers={SIGNATURE_HEADER: provider.sign(body)}, body=body
        )


def test_refunds_succeed_and_charges_follow_the_penalty_switch() -> None:
    assert (
        MockProvider("s")
        .refund(provider_transaction_id="t", amount_paise=100, idempotency_key="refund:1")
        .provider_refund_id.startswith("mock_rfnd_")
    )
    user = uuid.uuid4()
    charge = {"user_id": user, "amount_paise": 500, "currency": "INR", "reference": "b"}
    ok = MockProvider("s").charge_saved_method(**charge, idempotency_key="penalty:1")
    assert (ok.status, ok.failure_reason) == ("captured", None)
    refused = MockProvider("s", penalty_fail=True).charge_saved_method(
        **charge, idempotency_key="penalty:1"
    )
    assert (refused.status, refused.failure_reason) == ("failed", "card_declined")
    assert refused.provider_transaction_id == ok.provider_transaction_id  # same key, same id


def test_the_sender_reports_an_unreachable_api_as_a_provider_error() -> None:
    with socket.socket() as sock:  # a port nothing listens on
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with pytest.raises(ProviderError):
        HttpWebhookSender(f"http://127.0.0.1:{port}", timeout=2).post("/x", b"{}", {})
