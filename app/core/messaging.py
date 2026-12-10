"""Outgoing email and SMS behind one interface (spec 6.2 rule 4), so providers can be swapped
and tests can capture messages.

Development: email goes over SMTP to Mailpit; SMS goes to Mailpit too, as an email addressed to
`<digits>@sms.parkease.invalid`, so codes can be read at http://localhost:8025 and never appear
in logs (DECISIONS D12). Logs record that a message was sent and why, never its content or
recipient.

The Notification module (a later gate) builds its EMAIL and SMS channels on these senders.
"""

import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Literal, Protocol

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger

log = get_logger("app.messaging")

SMS_MAILBOX_DOMAIN = "sms.parkease.invalid"


@dataclass(frozen=True)
class OutgoingMessage:
    channel: Literal["EMAIL", "SMS"]
    to: str  # email address or E.164 phone number
    subject: str  # used for email; SMS ignores it
    body: str
    purpose: str  # short label for logs, e.g. "phone_otp"


class Messenger(Protocol):
    def send(self, message: OutgoingMessage) -> None:
        """Deliver or raise AppError(PROVIDER_UNAVAILABLE)."""
        ...


def provider_unavailable() -> AppError:
    return AppError(
        "PROVIDER_UNAVAILABLE", "We could not send the message. Please try again shortly.", 503
    )


class SmtpMessenger:
    """Email over SMTP; SMS delivered as email to the Mailpit inbox (development provider)."""

    def __init__(self, host: str, port: int, mail_from: str, timeout: float = 5.0) -> None:
        self._host = host
        self._port = port
        self._mail_from = mail_from
        self._timeout = timeout

    def send(self, message: OutgoingMessage) -> None:
        email = EmailMessage()
        email["From"] = self._mail_from
        if message.channel == "SMS":
            digits = message.to.lstrip("+")
            email["To"] = f"{digits}@{SMS_MAILBOX_DOMAIN}"
            email["Subject"] = f"SMS to {message.to}"
        else:
            email["To"] = message.to
            email["Subject"] = message.subject
        email.set_content(message.body)
        try:
            with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as smtp:
                smtp.send_message(email)
        except (OSError, smtplib.SMTPException) as exc:
            log.error(
                "message.failed",
                channel=message.channel,
                purpose=message.purpose,
                error=type(exc).__name__,
            )
            raise provider_unavailable() from exc
        log.info("message.sent", channel=message.channel, purpose=message.purpose)


def make_messenger(settings: Settings) -> Messenger:
    return SmtpMessenger(settings.smtp_host, settings.smtp_port, settings.mail_from)
