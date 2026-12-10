"""Email and SMS delivery through the SMTP messenger into the real Mailpit (spec 6.2 rule 4)."""

import json
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any

import pytest

from app.core.errors import AppError
from app.core.messaging import OutgoingMessage, SmtpMessenger
from tests.conftest import TEST_MAILPIT_API, TEST_SMTP_HOST


def _find_in_mailpit(subject_marker: str) -> dict[str, Any]:
    query = urllib.parse.urlencode({"query": subject_marker})
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with urllib.request.urlopen(f"{TEST_MAILPIT_API}/api/v1/search?{query}", timeout=5) as r:  # noqa: S310 - test-only local URL
            messages = json.load(r)["messages"]
        if messages:
            summary: dict[str, Any] = messages[0]
            return summary
        time.sleep(0.1)
    raise AssertionError(f"no message matching {subject_marker!r} reached Mailpit")


def test_email_is_delivered_over_smtp() -> None:
    marker = uuid.uuid4().hex
    SmtpMessenger(TEST_SMTP_HOST, 1025, "ParkEase <no-reply@parkease.local>").send(
        OutgoingMessage(
            channel="EMAIL",
            to="driver@example.com",
            subject=f"Test {marker}",
            body="Hello",
            purpose="test",
        )
    )
    found = _find_in_mailpit(marker)
    assert found["To"][0]["Address"] == "driver@example.com"
    assert found["From"]["Address"] == "no-reply@parkease.local"


def test_sms_lands_in_mailpit_addressed_by_phone_number() -> None:
    marker = uuid.uuid4().hex
    SmtpMessenger(TEST_SMTP_HOST, 1025, "ParkEase <no-reply@parkease.local>").send(
        OutgoingMessage(channel="SMS", to="+919876543210", subject="", body=marker, purpose="test")
    )
    found = _find_in_mailpit(marker)
    assert found["To"][0]["Address"] == "919876543210@sms.parkease.invalid"
    assert found["Subject"] == "SMS to +919876543210"


def test_unreachable_smtp_is_provider_unavailable_and_logs_no_content(
    capsys: pytest.CaptureFixture[str],
) -> None:
    messenger = SmtpMessenger("127.0.0.1", 1, "x@parkease.local", timeout=1)
    with pytest.raises(AppError) as raised:
        messenger.send(
            OutgoingMessage(
                channel="SMS",
                to="+919876543210",
                subject="",
                body="code 123456",
                purpose="phone_otp",
            )
        )
    assert (raised.value.code, raised.value.status_code) == ("PROVIDER_UNAVAILABLE", 503)
    output = capsys.readouterr().out
    assert '"event": "message.failed"' in output
    assert "123456" not in output and "9876543210" not in output
