"""Administration API (spec 8.15) against real PostgreSQL: user, booking and payment lookups
(ADMIN-F1/F4/F5), the audit log (ADMIN-F11), platform configuration with audited changes
(ADMIN-F10), and the metrics summary (spec 20.3) on a small fixture dataset."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core import analytics
from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher
from app.core.platform_config import DEFAULTS, Policies, load_policies
from app.modules.access.models import EntryLog
from app.modules.booking.models import Booking, BookingStatusHistory
from app.modules.dispute.models import Dispute
from app.modules.geo.models import SearchEvent
from app.modules.host.models import Host
from app.modules.payment import ledger
from app.modules.payment.models import LedgerEntry, Payment
from app.modules.risk.models import RiskFlag
from app.worker import build_registry
from tests.factories import (
    bearer,
    book,
    booking_body,
    create_user,
    insert_booking,
    insert_host,
    insert_listing,
    paid_booking,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295


def at(day: int, hour: int = 12, minute: int = 0, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


def run_outbox(session_factory: sessionmaker[Session]) -> None:
    OutboxDispatcher(session_factory, build_registry()).run_batch()


ADMIN_READS = [
    "/admin/users",
    "/admin/bookings",
    "/admin/payments",
    "/admin/audit-logs",
    "/admin/config",
    "/admin/metrics/summary",
]


def test_admin_routes_need_the_admin_role(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    driver = bearer(settings, create_user(session_factory))
    for path in ADMIN_READS:
        assert client.get(API + path).status_code == 401, path
        assert client.get(API + path, headers=driver).status_code == 403, path
    put = client.put(
        f"{API}/admin/config", headers=driver, json={"values": {"reservation_ttl_minutes": 5}}
    )
    assert put.status_code == 403


# ---------- ADMIN-F1 users ----------


def test_admin_f1_users_by_status_role_and_search(
    client: TestClient, admin: dict[str, str], session_factory: sessionmaker[Session]
) -> None:
    asha = create_user(session_factory, name="Asha Rao", email="asha.rao@example.com")
    create_user(session_factory, name="Bina", status="SUSPENDED")
    create_user(session_factory, name="Chetan 100% sure", roles=("DRIVER", "HOST"))

    def ids(**params: Any) -> list[str]:
        response = client.get(f"{API}/admin/users", headers=admin, params=params)
        assert response.status_code == 200, response.text
        return [item["name"] for item in response.json()["items"]]

    assert ids(q="ASHA") == ["Asha Rao"]
    assert ids(q="rao@exa") == ["Asha Rao"]
    assert ids(q=str(asha)) == ["Asha Rao"]  # a whole id finds its user (the console links by id)
    assert ids(q=str(asha)[:8]) == []  # part of an id is only text
    assert ids(status="SUSPENDED") == ["Bina"]
    assert ids(role="HOST") == ["Chetan 100% sure"]
    assert ids(q="0%") == ["Chetan 100% sure"]  # % is matched literally
    assert ids(q="__") == []  # and so is _
    page = client.get(f"{API}/admin/users", headers=admin, params={"limit": 2}).json()
    assert (len(page["items"]), page["total"]) == (2, 4)  # with the admin
    found = client.get(f"{API}/admin/users", headers=admin, params={"q": "Asha"}).json()
    assert found["items"][0]["id"] == str(asha)
    assert "suspended_reason" in found["items"][0]
    assert client.get(f"{API}/admin/users", headers=admin, params={"q": "a"}).status_code == 422


# ---------- ADMIN-F4 / F5 bookings and payments ----------


def test_admin_f4_f5_booking_and_payment_lookup(
    client: TestClient,
    settings: Settings,
    admin: dict[str, str],
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    driver_id = create_user(session_factory)
    spot = insert_listing(session_factory, insert_host(session_factory), LAT, LNG)
    start = frozen_clock + timedelta(hours=3)
    booking, intent = paid_booking(
        client, bearer(settings, driver_id), spot, start, start + timedelta(hours=2)
    )
    run_outbox(session_factory)

    listed = client.get(
        f"{API}/admin/bookings", headers=admin, params={"user_id": str(driver_id)}
    ).json()
    assert listed["total"] == 1
    item = listed["items"][0]
    assert (item["id"], item["user_id"], item["status"]) == (
        booking["id"],
        str(driver_id),
        "CONFIRMED",
    )
    for params, total in [
        ({"listing_id": str(spot)}, 1),
        ({"listing_id": str(uuid.uuid4())}, 0),
        ({"status": "CONFIRMED"}, 1),
        ({"status": "CANCELLED"}, 0),
        ({"from": start.isoformat(), "to": (start + timedelta(minutes=1)).isoformat()}, 1),
        ({"from": (start + timedelta(minutes=1)).isoformat()}, 0),
    ]:
        page = client.get(f"{API}/admin/bookings", headers=admin, params=params).json()
        assert page["total"] == total, params

    detail = client.get(f"{API}/admin/bookings/{booking['id']}", headers=admin).json()
    assert [change["to_status"] for change in detail["history"]] == ["PENDING", "CONFIRMED"]
    assert detail["history"][1]["from_status"] == "PENDING"
    assert detail["payment_id"] == intent["payment_id"]
    missing = client.get(f"{API}/admin/bookings/{uuid.uuid4()}", headers=admin)
    assert missing.status_code == 404

    payments = client.get(
        f"{API}/admin/payments", headers=admin, params={"booking_id": booking["id"]}
    ).json()
    assert payments["total"] == 1
    payment = payments["items"][0]
    assert (payment["payment_type"], payment["status"], payment["user_id"]) == (
        "BOOKING",
        "CAPTURED",
        str(driver_id),
    )
    assert payment["provider_transaction_id"] == intent["provider_transaction_id"]
    filtered = client.get(
        f"{API}/admin/payments", headers=admin, params={"status": "FAILED"}
    ).json()
    assert filtered["total"] == 0

    detail = client.get(f"{API}/admin/payments/{payment['id']}", headers=admin).json()
    assert "CAPTURED" in [event["to_status"] for event in detail["events"]]
    assert {entry["entry_type"] for entry in detail["ledger"]} == {"CAPTURE", "COMMISSION"}
    assert sum(entry["amount_paise"] for entry in detail["ledger"]) == payment["amount_paise"]
    assert client.get(f"{API}/admin/payments/{uuid.uuid4()}", headers=admin).status_code == 404


def test_a_booking_records_its_search_session(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    """Spec 20.3 search-to-booking time: the booking keeps the tab's X-Search-Session."""
    driver = bearer(settings, create_user(session_factory))
    spot = insert_listing(session_factory, insert_host(session_factory), LAT, LNG, capacity=2)
    start = frozen_clock + timedelta(hours=3)
    for header in ["tab-0123456789", "bad session!"]:
        response = client.post(
            f"{API}/bookings",
            headers={
                **driver,
                "Idempotency-Key": uuid.uuid4().hex,
                "X-Search-Session": header,
            },
            json=booking_body(spot, start, start + timedelta(hours=1)),
        )
        assert response.status_code == 201, response.text
    replay_key = uuid.uuid4().hex
    for _ in range(2):  # a replayed request is not a second booking
        book(
            client,
            driver,
            spot,
            start + timedelta(hours=2),
            start + timedelta(hours=3),
            key=replay_key,
        )
    with session_factory() as session:
        rows = session.execute(
            select(analytics.AnalyticsEvent.session_id, analytics.AnalyticsEvent.payload)
            .where(analytics.AnalyticsEvent.event_type == analytics.BOOKING_CREATED)
            .order_by(analytics.AnalyticsEvent.id)
        ).all()
    assert [row[0] for row in rows] == ["tab-0123456789", None, None]
    assert set(rows[0][1]) == {"booking_id", "listing_id"}


# ---------- ADMIN-F10 configuration ----------


def put_config(client: TestClient, admin: dict[str, str], **values: Any) -> Any:
    return client.put(f"{API}/admin/config", headers=admin, json={"values": values})


def config_audits(session_factory: sessionmaker[Session]) -> list[AuditLog]:
    with session_factory() as session:
        return list(
            session.execute(
                select(AuditLog).where(AuditLog.action == "config.update").order_by(AuditLog.id)
            ).scalars()
        )


def test_admin_f10_config_read_and_audited_change(
    client: TestClient, admin: dict[str, str], session_factory: sessionmaker[Session]
) -> None:
    view = client.get(f"{API}/admin/config", headers=admin).json()
    assert [item["key"] for item in view["items"]] == list(Policies.model_fields)
    ttl = next(item for item in view["items"] if item["key"] == "reservation_ttl_minutes")
    assert (ttl["value"], ttl["default"], ttl["stored"]) == (10, 10, False)

    changed = put_config(client, admin, reservation_ttl_minutes=15)
    assert changed.status_code == 200, changed.text
    ttl = next(item for item in changed.json()["items"] if item["key"] == "reservation_ttl_minutes")
    assert (ttl["value"], ttl["stored"]) == (15, True)
    assert ttl["updated_by"] is not None
    with session_factory() as session:
        assert load_policies(session).reservation_ttl_minutes == 15  # in force at once
    [audit] = config_audits(session_factory)
    assert (audit.entity_type, audit.entity_id) == ("platform_config", "reservation_ttl_minutes")
    assert audit.before == {"value": None, "stored": False}
    assert audit.after == {"value": 15, "stored": True}
    assert audit.actor_role == "ADMIN"

    assert put_config(client, admin, reservation_ttl_minutes=15).status_code == 200
    assert len(config_audits(session_factory)) == 1  # nothing changed, nothing audited
    again = put_config(client, admin, reservation_ttl_minutes=20)  # a stored value changes
    ttl = next(item for item in again.json()["items"] if item["key"] == "reservation_ttl_minutes")
    assert (ttl["value"], ttl["stored"]) == (20, True)  # the answer shows the new value

    nested = put_config(client, admin, penalty_policy={"grace_minutes": 5})
    policy = next(item for item in nested.json()["items"] if item["key"] == "penalty_policy")
    assert policy["value"] == {
        **DEFAULTS.penalty_policy.model_dump(mode="json"),
        "grace_minutes": 5,
    }

    # One bad value: nothing is written, the valid one included.
    bad = put_config(client, admin, min_payout_paise=500, reservation_ttl_minutes=0)
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "VALIDATION_ERROR"
    assert bad.json()["error"]["details"]["fields"][0]["field"] == "reservation_ttl_minutes"
    unknown = put_config(client, admin, qr_active_kid="k2")
    assert unknown.status_code == 422
    assert unknown.json()["error"]["details"] == {"keys": ["qr_active_kid"]}
    assert client.put(f"{API}/admin/config", headers=admin, json={"values": {}}).status_code == 422
    with session_factory() as session:
        policies = load_policies(session)
    assert (policies.reservation_ttl_minutes, policies.min_payout_paise) == (20, 10_000)

    reset = put_config(client, admin, reservation_ttl_minutes=None)
    ttl = next(item for item in reset.json()["items"] if item["key"] == "reservation_ttl_minutes")
    assert (ttl["value"], ttl["stored"]) == (10, False)
    last = config_audits(session_factory)[-1]
    assert (last.before, last.after) == (
        {"value": 20, "stored": True},
        {"value": None, "stored": False},
    )
    assert len(config_audits(session_factory)) == 4  # ttl set, ttl changed, penalty, ttl reset


# ---------- ADMIN-F11 audit log ----------


def test_admin_f11_audit_log_filters(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
) -> None:
    admin_id = create_user(session_factory, roles=("ADMIN",))
    admin = bearer(settings, admin_id)
    other_admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    target = create_user(session_factory)
    put_config(client, admin, reservation_ttl_minutes=12)
    put_config(client, other_admin, min_payout_paise=20_000)
    suspended = client.post(
        f"{API}/admin/users/{target}/suspend", headers=admin, json={"reason": "Chargebacks"}
    )
    assert suspended.status_code == 200, suspended.text

    def actions(**params: Any) -> list[str]:
        response = client.get(f"{API}/admin/audit-logs", headers=admin, params=params)
        assert response.status_code == 200, response.text
        return [item["action"] for item in response.json()["items"]]

    assert actions() == ["user.suspended", "config.update", "config.update"]  # newest first
    assert actions(action="config.") == ["config.update", "config.update"]
    assert actions(action="config") == []  # a whole action unless it ends in '.'
    assert actions(entity_type="user", entity_id=str(target)) == ["user.suspended"]
    assert actions(actor_id=str(admin_id)) == ["user.suspended", "config.update"]
    assert actions(entity_id="min_payout_paise") == ["config.update"]
    assert actions(**{"to": "2020-01-01T00:00:00+00:00"}) == []
    page = client.get(f"{API}/admin/audit-logs", headers=admin, params={"limit": 1}).json()
    assert (len(page["items"]), page["total"]) == (1, 3)
    entry = page["items"][0]
    assert entry["after"]["status"] == "SUSPENDED"
    assert entry["request_id"]


# ---------- spec 20.3 metrics summary ----------

PERIOD = {"from": "2026-12-01T00:00:00+00:00", "to": "2026-12-11T00:00:00+00:00"}


def _set(session: Session, model: Any, row_id: Any, **values: Any) -> None:
    session.execute(update(model).where(model.id == row_id).values(**values))


def _booking(
    session_factory: sessionmaker[Session],
    listing: uuid.UUID,
    driver: uuid.UUID,
    created: datetime,
    status: str,
    history: list[str],
    *,
    slot: int,
) -> uuid.UUID:
    start = created + timedelta(days=1)
    booking_id = insert_booking(
        session_factory,
        listing,
        driver,
        start,
        start + timedelta(hours=2),
        status=status,
        slot_index=slot,
    )
    with session_factory() as session:
        _set(session, Booking, booking_id, created_at=created)
        previous = None
        for index, to_status in enumerate(history):
            session.add(
                BookingStatusHistory(
                    booking_id=booking_id,
                    from_status=previous,
                    to_status=to_status,
                    actor="system",
                    created_at=created + timedelta(minutes=index),
                )
            )
            previous = to_status
        session.commit()
    return booking_id


def _payment(
    session: Session,
    booking: uuid.UUID,
    driver: uuid.UUID,
    created: datetime,
    status: str,
    amount: int,
    *,
    payment_type: str = "BOOKING",
    original: uuid.UUID | None = None,
) -> uuid.UUID:
    payment = Payment(
        booking_id=booking,
        user_id=driver,
        amount_paise=amount,
        payment_type=payment_type,
        provider="mock",
        status=status,
        idempotency_key=uuid.uuid4().hex,
        original_payment_id=original,
        created_at=created,
        updated_at=created,
    )
    session.add(payment)
    session.flush()
    return payment.id


def _ledger(
    session: Session, booking: uuid.UUID, entries: list[ledger.Entry], created: datetime
) -> None:
    session.add_all(
        LedgerEntry(
            booking_id=booking,
            account=entry.account,
            entry_type=entry.entry_type,
            amount_paise=entry.amount_paise,
            created_at=created,
        )
        for entry in entries
    )


def test_metrics_summary_spec_20_3_on_a_fixture_dataset(
    client: TestClient,
    admin: dict[str, str],
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    # Supply: two verified hosts (and one waiting); four listings, two of them live.
    host_a, host_b = insert_host(session_factory), insert_host(session_factory)
    insert_host(session_factory, status="PENDING")
    l1 = insert_listing(session_factory, host_a, LAT, LNG, capacity=2, created_at=at(20, month=11))
    l2 = insert_listing(session_factory, host_a, LAT, LNG, capacity=4, created_at=at(5))
    insert_listing(session_factory, host_b, LAT, LNG, is_active=False, created_at=at(6))
    insert_listing(
        session_factory, host_b, LAT, LNG, verification_status="PENDING", created_at=at(7)
    )

    # Demand: four bookings made in the period (three confirmed, by two drivers), one before.
    d1, d2, d3 = (create_user(session_factory) for _ in range(3))
    b1 = _booking(
        session_factory, l2, d1, at(5, 10, 10), "CONFIRMED", ["PENDING", "CONFIRMED"], slot=1
    )
    b2 = _booking(
        session_factory,
        l2,
        d1,
        at(6, 9, 30),
        "COMPLETED",
        ["PENDING", "CONFIRMED", "CHECKED_IN", "COMPLETED"],
        slot=2,
    )
    b3 = _booking(
        session_factory,
        l1,
        d2,
        at(6, 11),
        "CANCELLED",
        ["PENDING", "CONFIRMED", "CANCELLED"],
        slot=1,
    )
    b4 = _booking(session_factory, l1, d3, at(7), "EXPIRED", ["PENDING", "EXPIRED"], slot=2)
    b0 = _booking(
        session_factory, l1, d2, at(25, month=11), "COMPLETED", ["PENDING", "CONFIRMED"], slot=1
    )

    with session_factory() as session:
        # Searches: four in the period; two sessions that went on to book.
        for session_id, when in [
            ("session-a", at(5, 10)),
            ("session-a", at(5, 10, 5)),
            ("session-b", at(6, 9)),
            (None, at(8)),
            (None, at(25, month=11)),
        ]:
            session.add(SearchEvent(session_id=session_id, created_at=when))
        for event_type, session_id, when in [
            (analytics.BOOKING_CREATED, "session-a", at(5, 10, 10)),  # 600 s after its search
            (analytics.BOOKING_CREATED, "session-b", at(6, 9, 30)),  # 1800 s
            (analytics.BOOKING_CREATED, "session-b", at(8)),  # not the session's first booking
            (analytics.BOOKING_CREATED, "session-c", at(6, 11)),  # never searched
            (analytics.BOOKING_CREATED, None, at(7)),
            (analytics.BOOKING_CONFLICT, None, at(7)),
            (analytics.BOOKING_CONFLICT, None, at(28, month=11)),
        ]:
            session.add(
                analytics.AnalyticsEvent(
                    event_type=event_type, session_id=session_id, created_at=when
                )
            )

        # Revenue: three captures in the period (40,000), a 5,000 refund, a 5,000 late fee.
        _payment(session, b1, d1, at(5, 10, 20), "CAPTURED", 10_000)
        _payment(session, b2, d1, at(6, 9, 40), "CAPTURED", 20_000)
        p3 = _payment(session, b3, d2, at(6, 11, 5), "PARTIALLY_REFUNDED", 10_000)
        _payment(session, b4, d3, at(7), "FAILED", 10_000)
        _payment(session, b0, d2, at(25, month=11), "CAPTURED", 10_000)
        _payment(session, b3, d2, at(6, 12), "REFUNDED", 5_000, payment_type="REFUND", original=p3)
        _ledger(session, b1, ledger.capture(10_000, 1000, host_a), at(5, 10, 20))
        _ledger(session, b2, ledger.capture(20_000, 1000, host_a), at(6, 9, 40))
        _ledger(session, b3, ledger.capture(10_000, 1000, host_a), at(6, 11, 5))
        _ledger(
            session,
            b3,
            ledger.refund(
                amount_paise=10_000,
                commission_bps=1000,
                refunded_before_paise=0,
                refund_paise=5_000,
                host_id=host_a,
                completed=False,
            ),
            at(6, 12),
        )
        _ledger(session, b2, ledger.penalty(5_000, 8000, host_a), at(7))
        _ledger(session, b0, ledger.capture(10_000, 1000, host_a), at(25, month=11))

        # Trust: QR scans (three granted, one refused, a repeated request and an old refusal
        # that do not count), a dispute, and risk flags.
        for booking, action, reason, when in [
            (b1, "ENTRY", None, at(6, 10)),
            (b2, "ENTRY", None, at(7, 9)),
            (b2, "EXIT", None, at(7, 11)),
            (None, "ENTRY", "EXPIRED_QR", at(8)),
            (None, "ENTRY", "DUPLICATE_REQUEST", at(8)),
            (None, "ENTRY", "INVALID_SIGNATURE", at(25, month=11)),
        ]:
            session.add(
                EntryLog(
                    booking_id=booking,
                    spot_id=l2,
                    action=action,
                    success=reason is None,
                    reason_if_failed=reason,
                    request_id=uuid.uuid4().hex,
                    scanned_at=when,
                )
            )
        host_user = session.scalar(select(Host.user_id).where(Host.id == host_a))
        for booking, when in [(b2, at(8)), (b0, at(26, month=11))]:
            session.add(
                Dispute(
                    booking_id=booking,
                    opened_by=d1,
                    opened_as="DRIVER",
                    driver_id=d1,
                    host_user_id=host_user,
                    reason="The barrier was closed.",
                    created_at=when,
                )
            )
        for rule, subject, when in [
            ("RISK_FAILED_QR_SCANS", d1, at(7)),
            ("RISK_PAYMENT_FAILURES", d3, at(7)),
            ("RISK_FAILED_QR_SCANS", d2, at(20, month=11)),
        ]:
            session.add(
                RiskFlag(
                    subject_type="user",
                    subject_id=subject,
                    rule_code=rule,
                    score=50,
                    created_at=when,
                )
            )
        session.commit()

    response = client.get(f"{API}/admin/metrics/summary", headers=admin, params=PERIOD)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "from": "2026-12-01T00:00:00Z",
        "to": "2026-12-11T00:00:00Z",
        "supply": {
            "active_listings": 2,
            "verified_hosts": 2,
            "average_capacity": 3.0,
            "listing_activation": {"count": 1, "of": 3, "rate": 0.3333},
        },
        "demand": {
            "searches": 4,
            "booking_attempts": 5,  # four made, one that found no space
            "booking_conversion": {"count": 3, "of": 5, "rate": 0.6},
            "repeat_booking": {"count": 1, "of": 2, "rate": 0.5},
            "search_to_booking_median_seconds": 1200.0,
            "search_sessions_measured": 2,
        },
        "revenue": {
            "gmv_paise": 40_000,
            "commission_paise": 3_500,  # 4,000 less the refund's 500
            "average_booking_value_paise": 13_333,
            "revenue_per_listing_paise": 20_000,
            "penalty_revenue_paise": 5_000,
            "platform_penalty_paise": 1_000,
        },
        "trust": {
            "qr_scans": {"count": 3, "of": 4, "rate": 0.75},
            "failed_access_attempts": 1,
            "booking_conflicts": 1,
            "payment_failure": {"count": 1, "of": 4, "rate": 0.25},
            "refund": {"count": 1, "of": 3, "rate": 0.3333},
            "refunded_paise": 5_000,
            "dispute": {"count": 1, "of": 3, "rate": 0.3333},
            "risk_flags": 2,
            "risk_flags_by_rule": {"RISK_FAILED_QR_SCANS": 1, "RISK_PAYMENT_FAILURES": 1},
        },
    }


def test_metrics_summary_period_rules(
    client: TestClient, admin: dict[str, str], frozen_clock: datetime
) -> None:
    default = client.get(f"{API}/admin/metrics/summary", headers=admin).json()
    assert default["to"] == "2026-12-10T12:00:00Z"
    assert default["from"] == "2026-11-10T12:00:00Z"  # the last 30 days
    for params in [
        {"from": "2026-12-05T00:00:00+00:00", "to": "2026-12-05T00:00:00+00:00"},
        {"from": "2025-01-01T00:00:00+00:00", "to": "2026-12-01T00:00:00+00:00"},
        {"from": "2026-12-01T00:00:00"},  # no offset
    ]:
        response = client.get(f"{API}/admin/metrics/summary", headers=admin, params=params)
        assert response.status_code == 422, params
