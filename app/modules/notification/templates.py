"""What each notification says (spec 8.13), rendered from its stored payload when it is read
or sent, so wording can change without touching stored rows. Times are shown in India time,
amounts in rupees. Nothing here may include a token, code, address or document.

`KEY_TYPES` also go out by email (or SMS when the account has only a phone): the owner's
choice for Gate 7 (DECISIONS D61). Everything else is in-app only.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core.platform_config import BOOKING_TIMEZONE

INDIA = ZoneInfo(BOOKING_TIMEZONE)
BOOKINGS_PAGE = "/bookings.html"


@dataclass(frozen=True)
class Rendered:
    title: str
    body: str
    link: str | None  # a path on the site, or None


def _indian_grouping(whole: int) -> str:
    """12345600 -> "1,23,45,600" (lakh and crore grouping, as the site shows money)."""
    digits = str(whole)
    head, tail = digits[:-3], digits[-3:]
    groups: list[str] = []
    while len(head) > 2:
        head, group = head[:-2], head[-2:]
        groups.insert(0, group)
    return ",".join([head, *groups, tail] if head else [*groups, tail])


def rupees(paise: int) -> str:
    whole, part = divmod(int(paise), 100)
    text = _indian_grouping(whole)
    return f"₹{text}" if part == 0 else f"₹{text}.{part:02d}"


def when(value: str) -> str:
    """An ISO instant as India time, written as the site writes it: "Fri, 11 Dec, 6:30 pm"."""
    moment = datetime.fromisoformat(value).astimezone(INDIA)
    return f"{moment:%a}, {moment.day} {moment:%b}, {_clock(moment)}"


def _clock(moment: datetime) -> str:
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment:%M} {'am' if moment.hour < 12 else 'pm'}"


def period(start: str, end: str) -> str:
    """Like the site's formatPeriod: "Fri, 11 Dec, 6:00 pm to 8:00 pm", with both dates when
    it spans days."""
    first = datetime.fromisoformat(start).astimezone(INDIA)
    last = datetime.fromisoformat(end).astimezone(INDIA)
    until = _clock(last) if first.date() == last.date() else when(end)
    return f"{when(start)} to {until}"


def _place(payload: dict[str, Any]) -> str:
    return str(payload.get("listing_title") or "your parking space")


def _booking_confirmed(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "Booking confirmed",
        f"{_place(p)}, {period(p['start'], p['end'])}. "
        f"We received {rupees(p['amount_paise'])}. Your entry pass is ready in My bookings.",
        BOOKINGS_PAGE,
    )


def _booking_cancelled(p: dict[str, Any]) -> Rendered:
    by = {
        "host": "The host cancelled your booking",
        "admin": "ParkEase support cancelled your booking",
    }.get(str(p.get("by")), "Your booking was cancelled")
    refund = int(p.get("refund_paise", 0))
    money = (
        f" {rupees(refund)} will be refunded to your payment method."
        if refund > 0
        else " No refund applies under the cancellation policy."
    )
    return Rendered(
        "Booking cancelled", f"{by}: {_place(p)}, {when(p['start'])}.{money}", BOOKINGS_PAGE
    )


def _refund_paid(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "Refund sent",
        f"{rupees(p['amount_paise'])} for {_place(p)} is on its way back to your payment method.",
        BOOKINGS_PAGE,
    )


def _payment_failed(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "Payment did not go through",
        f"Your payment for {_place(p)} failed, so the space was released. You can book again.",
        BOOKINGS_PAGE,
    )


def _starting_soon(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "Your parking starts soon",
        f"{_place(p)} from {when(p['start'])}. Show your pass from My bookings at the gate.",
        BOOKINGS_PAGE,
    )


def _entry_recorded(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "You're parked",
        f"Entry recorded at {_place(p)}. Please leave by {when(p['end'])}.",
        BOOKINGS_PAGE,
    )


def _overstay_detected(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "Your parking time is over",
        f"Your booking at {_place(p)} ended at {when(p['end'])}. A late fee of "
        f"{rupees(p['fee_per_block_paise'])} applies for every {p['block_minutes']} minutes "
        "until you leave.",
        BOOKINGS_PAGE,
    )


def _booking_completed(p: dict[str, Any]) -> Rendered:
    fee = int(p.get("late_fee_paise", 0))
    extra = (
        f" You left late, so a late fee of {rupees(fee)} applies; "
        "we will charge your payment method."
        if fee > 0
        else " Thanks for parking with ParkEase."
    )
    return Rendered("Booking complete", f"You left {_place(p)}.{extra}", BOOKINGS_PAGE)


def _penalty_charged(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "Late fee charged",
        f"We charged {rupees(p['amount_paise'])} for leaving {_place(p)} late.",
        BOOKINGS_PAGE,
    )


def _penalty_failed(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "We couldn't charge the late fee",
        f"The late fee of {rupees(p['amount_paise'])} for {_place(p)} could not be charged. "
        "We will try again; the amount stays due until it is paid.",
        BOOKINGS_PAGE,
    )


def _penalty_waived(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "Late fee waived",
        f"The late fee of {rupees(p['amount_paise'])} for {_place(p)} was waived. "
        "You owe nothing for it.",
        BOOKINGS_PAGE,
    )


def _host_new_booking(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "New booking",
        f"{_place(p)} is booked for {period(p['start'], p['end'])} ({rupees(p['amount_paise'])}).",
        None,
    )


def _host_booking_cancelled(p: dict[str, Any]) -> Rendered:
    who = "You cancelled" if p.get("by") == "host" else "A booking was cancelled"
    return Rendered(
        "Booking cancelled",
        f"{who}: {_place(p)}, {when(p['start'])}. The space is free again.",
        None,
    )


def _host_verification(p: dict[str, Any]) -> Rendered:
    if p.get("result") == "VERIFIED":
        return Rendered(
            "You're verified",
            "Your host profile is verified. You can publish listings now.",
            None,
        )
    return Rendered(
        "Verification not approved",
        "Your host verification was not approved. Check the reason and submit it again.",
        None,
    )


def _listing_moderated(p: dict[str, Any]) -> Rendered:
    action = str(p.get("action"))
    text = {
        "verify": "was approved and can go live",
        "reject": "was not approved; check the reason and edit it",
        "suspend": "was suspended by ParkEase and is hidden from search",
    }.get(action, "was reviewed")
    return Rendered("Listing review", f"{_place(p)} {text}.", None)


RENDERERS: dict[str, Callable[[dict[str, Any]], Rendered]] = {
    "booking_confirmed": _booking_confirmed,
    "booking_cancelled": _booking_cancelled,
    "refund_paid": _refund_paid,
    "payment_failed": _payment_failed,
    "booking_starting_soon": _starting_soon,
    "entry_recorded": _entry_recorded,
    "overstay_detected": _overstay_detected,
    "booking_completed": _booking_completed,
    "penalty_charged": _penalty_charged,
    "penalty_failed": _penalty_failed,
    "penalty_waived": _penalty_waived,
    "host_new_booking": _host_new_booking,
    "host_booking_cancelled": _host_booking_cancelled,
    "host_verification": _host_verification,
    "listing_moderated": _listing_moderated,
}

# Also sent by email or SMS (DECISIONS D61).
KEY_TYPES = frozenset(
    {
        "booking_confirmed",
        "booking_cancelled",
        "booking_starting_soon",
        "overstay_detected",
        "penalty_charged",
        "penalty_failed",
        "host_new_booking",
        "host_booking_cancelled",
        "host_verification",
    }
)


def render(notification_type: str, payload: dict[str, Any]) -> Rendered:
    renderer = RENDERERS.get(notification_type)
    if renderer is None:  # a type from a newer release, read by an older one
        return Rendered("ParkEase", "You have an update.", None)
    return renderer(payload)


def email_body(rendered: Rendered, name: str, base_url: str) -> str:
    link = f"\n\nOpen ParkEase: {base_url.rstrip('/')}{rendered.link}" if rendered.link else ""
    return f"Hello {name},\n\n{rendered.body}{link}\n\nParkEase"


def sms_body(rendered: Rendered) -> str:
    return f"ParkEase: {rendered.body}"
