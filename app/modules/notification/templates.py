"""What each notification says (spec 8.13), rendered from its stored payload when it is read
or sent, so wording can change without touching stored rows. Times are shown in India time,
amounts in rupees. Nothing here may include a token, code, address or document.

`KEY_TYPES` also go out by email (or SMS when the account has only a phone): the owner's
choice for Gate 7 (DECISIONS D61). Everything else is in-app only.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from app.core.platform_config import BOOKING_TIMEZONE

INDIA = ZoneInfo(BOOKING_TIMEZONE)
BOOKINGS_PAGE = "/bookings.html"
HOST_EARNINGS_PAGE = "/host/earnings.html"
ONE_PLACE = Decimal("0.1")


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


def _for(p: dict[str, Any]) -> str | None:
    """Driver notices open My bookings; hosts have no page for them yet."""
    return BOOKINGS_PAGE if p.get("to") == "driver" else None


def _dispute_opened(p: dict[str, Any]) -> Rendered:
    about = f"{_place(p)}, {when(p['start'])}"
    if p.get("side") == "own":
        return Rendered(
            "Dispute received",
            f"We received your dispute about {about}. Our team will look at it and reply here.",
            _for(p),
        )
    if p.get("to") == "host":
        return Rendered(
            "A booking was disputed",
            f"A driver disputed their booking at {about}. Your earnings for it are held until "
            "our team settles it.",
            None,
        )
    return Rendered(
        "A booking was disputed",
        f"The host disputed your booking at {about}. Our team will look at it and reply here.",
        _for(p),
    )


def _dispute_resolved(p: dict[str, Any]) -> Rendered:
    about = f"{_place(p)}, {when(p['start'])}"
    answer = f" {p['resolution']}" if p.get("resolution") else ""
    if p.get("outcome") == "REJECTED":
        return Rendered(
            "Dispute closed",
            f"Our team closed the dispute about {about} without changes.{answer}",
            _for(p),
        )
    refund = int(p.get("refund_paise") or 0)
    money = ""
    if refund:
        money = (
            f" You will get a refund of {rupees(refund)}."
            if p.get("to") == "driver"
            else f" {rupees(refund)} is refunded to the driver."
        )
    return Rendered(
        "Dispute resolved",
        f"Our team resolved the dispute about {about}.{answer}{money}",
        _for(p),
    )


def _payout_processed(p: dict[str, Any]) -> Rendered:
    count = int(p.get("bookings") or 0)
    plural = "" if count == 1 else "s"
    return Rendered(
        "Payout sent",
        f"{rupees(int(p['net_paise']))} for {count} booking{plural} is on its way to your "
        "bank account.",
        HOST_EARNINGS_PAGE,
    )


def _rating_text(p: dict[str, Any]) -> str:
    if p.get("rating") is None:
        return ""
    now = Decimal(str(p["rating"]))
    text = f" Your rating is {now:.1f}"
    before = p.get("rating_before")
    if before is not None and Decimal(str(before)).quantize(ONE_PLACE) != now.quantize(ONE_PLACE):
        direction = "up" if now > Decimal(str(before)) else "down"
        text += f", {direction} from {Decimal(str(before)):.1f}"
    reviews = int(p.get("new_reviews") or 0)
    if reviews:
        text += f" ({reviews} new review{'' if reviews == 1 else 's'})"
    return text + "."


def _host_weekly_digest(p: dict[str, Any]) -> Rendered:
    bookings = int(p.get("bookings") or 0)
    return Rendered(
        "Your week on ParkEase",
        f"Last 7 days: {bookings} new booking{'' if bookings == 1 else 's'}, "
        f"{rupees(int(p.get('net_paise') or 0))} earned.{_rating_text(p)}",
        HOST_EARNINGS_PAGE,
    )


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
    "dispute_opened": _dispute_opened,
    "dispute_resolved": _dispute_resolved,
    "payout_processed": _payout_processed,
    "host_weekly_digest": _host_weekly_digest,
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
        "dispute_resolved",
        "payout_processed",
        "host_weekly_digest",
    }
)
# Of those, sent by email but never by SMS: a weekly summary is too chatty for a text.
EMAIL_ONLY_TYPES = frozenset({"host_weekly_digest"})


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
