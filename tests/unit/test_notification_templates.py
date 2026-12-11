"""What notifications say (spec 8.13): every type renders from its payload, in India time and
rupees, and only the owner's key types also go out by email or SMS (DECISIONS D61)."""

import uuid

import pytest

from app.modules.notification import templates
from app.modules.notification.templates import Rendered, render

BOOKING = {
    "booking_id": str(uuid.uuid4()),
    "listing_id": str(uuid.uuid4()),
    "listing_title": "Bandra basement",
    "start": "2026-12-11T12:30:00+00:00",  # 6:00 pm in India
    "end": "2026-12-11T14:30:00+00:00",
}
PAYLOADS: dict[str, dict[str, object]] = {
    "booking_confirmed": {**BOOKING, "amount_paise": 10_000},
    "booking_cancelled": {**BOOKING, "refund_paise": 5_050, "by": "host"},
    "refund_paid": {**BOOKING, "amount_paise": 5_050},
    "payment_failed": BOOKING,
    "booking_starting_soon": BOOKING,
    "entry_recorded": BOOKING,
    "overstay_detected": {
        **BOOKING,
        "grace_minutes": 10,
        "block_minutes": 15,
        "fee_per_block_paise": 5_000,
    },
    "booking_completed": {**BOOKING, "late_fee_paise": 10_000},
    "penalty_charged": {**BOOKING, "amount_paise": 10_000},
    "penalty_failed": {**BOOKING, "amount_paise": 10_000},
    "penalty_waived": {**BOOKING, "amount_paise": 10_000},
    "host_new_booking": {**BOOKING, "amount_paise": 10_000},
    "host_booking_cancelled": {**BOOKING, "by": "driver"},
    "host_verification": {"host_id": str(uuid.uuid4()), "result": "VERIFIED"},
    "listing_moderated": {
        "listing_id": str(uuid.uuid4()),
        "listing_title": "Bandra basement",
        "action": "reject",
    },
    "dispute_opened": {**BOOKING, "opened_as": "DRIVER", "side": "other", "to": "host"},
    "dispute_resolved": {
        **BOOKING,
        "outcome": "RESOLVED",
        "refund_paise": 5_000,
        "resolution": "Refunding half.",
        "to": "driver",
    },
    "payout_processed": {"payout_id": str(uuid.uuid4()), "net_paise": 125_050, "bookings": 3},
    "host_weekly_digest": {
        "host_id": str(uuid.uuid4()),
        "bookings": 5,
        "net_paise": 120_000,
        "rating": "4.30",
        "rating_before": "4.10",
        "new_reviews": 2,
    },
}


def test_every_type_has_a_sample_and_the_key_types_exist() -> None:
    assert set(PAYLOADS) == set(templates.RENDERERS)
    assert set(templates.RENDERERS) >= templates.KEY_TYPES


@pytest.mark.parametrize("notification_type", sorted(PAYLOADS))
def test_every_type_renders(notification_type: str) -> None:
    rendered = render(notification_type, PAYLOADS[notification_type])
    assert rendered.title and rendered.body.endswith(".")
    assert "{" not in rendered.body and "None" not in rendered.body
    payload = PAYLOADS[notification_type]
    host_facing = notification_type.startswith(("host_", "listing_", "payout_"))
    if host_facing or payload.get("to") == "host":  # hosts: their earnings page, or none
        assert rendered.link in (None, templates.HOST_EARNINGS_PAGE)
    else:
        assert rendered.link == templates.BOOKINGS_PAGE


def test_times_are_india_time_and_money_is_rupees() -> None:
    confirmed = render("booking_confirmed", PAYLOADS["booking_confirmed"])
    assert confirmed.body == (
        "Bandra basement, Fri, 11 Dec, 6:00 pm to 8:00 pm. We received ₹100. "
        "Your entry pass is ready in My bookings."
    )
    assert templates.rupees(5_050) == "₹50.50"
    assert [
        templates.rupees(paise) for paise in (0, 99_900, 100_000, 12_345_600, 1_234_567_800)
    ] == [
        "₹0",
        "₹999",
        "₹1,000",
        "₹1,23,456",
        "₹1,23,45,678",
    ]
    assert templates.when("2026-12-10T18:35:00+00:00") == "Fri, 11 Dec, 12:05 am"
    overnight = templates.period("2026-12-11T16:00:00+00:00", "2026-12-11T19:30:00+00:00")
    assert overnight == "Fri, 11 Dec, 9:30 pm to Sat, 12 Dec, 1:00 am"


def test_the_wording_follows_the_payload() -> None:
    cancelled = render("booking_cancelled", PAYLOADS["booking_cancelled"]).body
    assert cancelled.startswith("The host cancelled your booking: Bandra basement")
    assert "₹50.50 will be refunded" in cancelled
    no_refund = render("booking_cancelled", {**BOOKING, "refund_paise": 0, "by": "driver"}).body
    assert no_refund.startswith("Your booking was cancelled")
    assert "No refund applies" in no_refund
    late = render("booking_completed", PAYLOADS["booking_completed"]).body
    assert "late fee of ₹100 applies" in late
    on_time = render("booking_completed", {**BOOKING, "late_fee_paise": 0}).body
    assert on_time == "You left Bandra basement. Thanks for parking with ParkEase."
    overstay = render("overstay_detected", PAYLOADS["overstay_detected"]).body
    assert "₹50 applies for every 15 minutes" in overstay
    rejected = render("host_verification", {"result": "REJECTED"})
    assert rejected.title == "Verification not approved"
    untitled = render("payment_failed", {**BOOKING, "listing_title": None}).body
    assert "your parking space" in untitled


def test_an_unknown_type_still_renders() -> None:
    assert render("from_a_newer_release", {}) == Rendered("ParkEase", "You have an update.", None)


def test_email_and_sms_bodies() -> None:
    rendered = render("booking_starting_soon", BOOKING)
    email = templates.email_body(rendered, "Asha", "https://parkease.test/")
    assert email.startswith("Hello Asha,\n\nBandra basement from Fri, 11 Dec, 6:00 pm.")
    assert email.endswith("Open ParkEase: https://parkease.test/bookings.html\n\nParkEase")
    host = templates.email_body(
        render("host_new_booking", PAYLOADS["host_new_booking"]), "Ravi", "x"
    )
    assert "Open ParkEase" not in host
    assert templates.sms_body(rendered).startswith("ParkEase: Bandra basement from")


def test_dispute_notices_follow_who_reads_them() -> None:
    def text(**payload: object) -> Rendered:
        return render(payload.pop("type"), {**BOOKING, **payload})  # type: ignore[arg-type]

    own = text(type="dispute_opened", opened_as="DRIVER", side="own", to="driver")
    assert own.title == "Dispute received"
    assert own.link == templates.BOOKINGS_PAGE
    host = text(type="dispute_opened", opened_as="DRIVER", side="other", to="host")
    assert "Your earnings for it are held" in host.body
    assert host.link is None
    driver = text(type="dispute_opened", opened_as="HOST", side="other", to="driver")
    assert driver.body.startswith("The host disputed your booking at Bandra basement")
    refunded = text(type="dispute_resolved", outcome="RESOLVED", refund_paise=5_000, to="driver")
    assert refunded.body.endswith("You will get a refund of ₹50.")
    for_host = text(
        type="dispute_resolved", outcome="RESOLVED", refund_paise=5_000, to="host", resolution="X."
    )
    assert for_host.body.endswith("X. ₹50 is refunded to the driver.")
    rejected = text(type="dispute_resolved", outcome="REJECTED", to="driver", resolution="No.")
    assert rejected.title == "Dispute closed"
    assert rejected.body.endswith("without changes. No.")


def test_payout_and_weekly_digest_wording() -> None:
    payout = render("payout_processed", PAYLOADS["payout_processed"])
    assert payout.body == "₹1,250.50 for 3 bookings is on its way to your bank account."
    assert payout.link == "/host/earnings.html"
    digest = render("host_weekly_digest", PAYLOADS["host_weekly_digest"])
    assert digest.body == (
        "Last 7 days: 5 new bookings, ₹1,200 earned. Your rating is 4.3, up from 4.1 "
        "(2 new reviews)."
    )
    same = render(
        "host_weekly_digest",
        {"bookings": 1, "net_paise": 9_000, "rating": "4.32", "rating_before": "4.29"},
    )
    assert same.body == "Last 7 days: 1 new booking, ₹90 earned. Your rating is 4.3."
    unrated = render("host_weekly_digest", {"bookings": 0, "net_paise": 0, "new_reviews": 0})
    assert unrated.body == "Last 7 days: 0 new bookings, ₹0 earned."
    assert "host_weekly_digest" in templates.EMAIL_ONLY_TYPES
