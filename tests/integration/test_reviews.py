"""Reviews and ratings (spec 8.11: REV-F1 to F5, REV-R1 to R4) against real PostgreSQL: only
the driver of a completed booking reviews it, once, even when two requests race; the listing's
rating is recomputed with every review, hide and restore, and reviews of one listing arriving
together are all counted; host ratings are weighted by review count; reports and moderation
are audited."""

import threading
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.audit import AuditLog
from app.core.auth import Principal, Role
from app.core.config import Settings
from app.core.errors import AppError
from app.modules.listing.models import ParkingSpot
from app.modules.review import service as review_service
from app.modules.review.models import Review, ReviewReport
from app.modules.review.schemas import ReviewRequest
from tests.factories import bearer, create_user, insert_booking, insert_host, insert_listing

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295


@pytest.fixture
def driver_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory, name="Asha Rao")


@pytest.fixture
def driver(settings: Settings, driver_id: uuid.UUID) -> dict[str, str]:
    return bearer(settings, driver_id)


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


@pytest.fixture
def host_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_host(session_factory)


@pytest.fixture
def spot(session_factory: sessionmaker[Session], host_id: uuid.UUID) -> uuid.UUID:
    return insert_listing(session_factory, host_id, LAT, LNG, title="Bandra basement", capacity=5)


_DAY = [0]


def booking(
    session_factory: sessionmaker[Session],
    listing_id: uuid.UUID,
    user_id: uuid.UUID,
    status: str = "COMPLETED",
) -> uuid.UUID:
    """A booking of its own day, so bookings never overlap on a space."""
    _DAY[0] += 1
    start = datetime(2026, 11, 1, 10, tzinfo=UTC) - timedelta(days=_DAY[0])
    return insert_booking(
        session_factory, listing_id, user_id, start, start + timedelta(hours=2), status=status
    )


def review(
    client: TestClient, headers: dict[str, str], booking_id: uuid.UUID, rating: int, **body: Any
) -> Any:
    return client.post(
        f"{API}/bookings/{booking_id}/review", headers=headers, json={"rating": rating, **body}
    )


def rating_of(session_factory: sessionmaker[Session], listing_id: uuid.UUID) -> tuple[Decimal, int]:
    with session_factory() as session:
        spot = session.get(ParkingSpot, listing_id)
        assert spot is not None
        return spot.rating_avg, spot.rating_count


# ---------- REV-F1, F2, R1 to R3: submit ----------


def test_a_driver_reviews_a_completed_booking_once_REV_F1_F2_R1_R2_R3(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    spot: uuid.UUID,
) -> None:
    booking_id = booking(session_factory, spot, driver_id)
    response = review(client, driver, booking_id, 4, comment="  Easy to find, clean.  ")
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["booking_id"], body["listing_id"]) == (str(booking_id), str(spot))  # REV-R3
    assert (body["rating"], body["comment"], body["status"]) == (
        4,
        "Easy to find, clean.",
        "VISIBLE",
    )
    assert rating_of(session_factory, spot) == (Decimal("4.00"), 1)
    listing = client.get(f"{API}/listings/{spot}").json()
    assert (listing["rating_avg"], listing["rating_count"]) == (4.0, 1)

    again = review(client, driver, booking_id, 1)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "ALREADY_REVIEWED"  # REV-R2
    assert rating_of(session_factory, spot) == (Decimal("4.00"), 1)
    mine = client.get(f"{API}/reviews/mine", headers=driver).json()["items"]
    assert [item["id"] for item in mine] == [body["id"]]


@pytest.mark.parametrize("status", ["PENDING", "CONFIRMED", "CHECKED_IN", "CANCELLED", "EXPIRED"])
def test_only_a_completed_booking_can_be_reviewed_REV_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    spot: uuid.UUID,
    status: str,
) -> None:
    booking_id = booking(session_factory, spot, driver_id, status=status)
    response = review(client, driver, booking_id, 5)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_TRANSITION"
    assert rating_of(session_factory, spot) == (Decimal("0.00"), 0)


def test_only_the_bookings_driver_reviews_it_REV_R1(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    admin: dict[str, str],
    spot: uuid.UUID,
) -> None:
    booking_id = booking(session_factory, spot, driver_id)
    stranger = bearer(settings, create_user(session_factory))
    for headers in (stranger, admin):
        response = review(client, headers, booking_id, 5)
        assert response.status_code == 404
    assert client.post(f"{API}/bookings/{booking_id}/review", json={"rating": 5}).status_code == 401
    unknown = review(client, bearer(settings, driver_id), uuid.uuid4(), 5)
    assert unknown.status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"rating": 0},
        {"rating": 6},
        {"rating": "five"},
        {},
        {"rating": 5, "comment": "x" * 1001},
        {"rating": 5, "stars": 5},
    ],
)
def test_review_input_is_checked(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    spot: uuid.UUID,
    body: dict[str, Any],
) -> None:
    booking_id = booking(session_factory, spot, driver_id)
    response = client.post(f"{API}/bookings/{booking_id}/review", headers=driver, json=body)
    assert response.status_code == 422


def test_a_blank_comment_is_stored_as_none(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    spot: uuid.UUID,
) -> None:
    booking_id = booking(session_factory, spot, driver_id)
    assert review(client, driver, booking_id, 3, comment="   ").json()["comment"] is None


def test_two_racing_reviews_of_one_booking_make_one_REV_R2(
    session_factory: sessionmaker[Session], driver_id: uuid.UUID, spot: uuid.UUID
) -> None:
    booking_id = booking(session_factory, spot, driver_id)
    principal = Principal(user_id=driver_id, roles=frozenset({Role.DRIVER}))
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def submit(rating: int) -> None:
        with session_factory() as session:
            barrier.wait()
            try:
                review_service.submit(session, principal, booking_id, ReviewRequest(rating=rating))
                outcomes.append("created")
            except AppError as error:
                outcomes.append(error.code)

    threads = [threading.Thread(target=submit, args=(rating,)) for rating in (2, 5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert sorted(outcomes) == ["ALREADY_REVIEWED", "created"]
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Review)) == 1
        rating = session.scalar(select(Review.rating))
    assert rating_of(session_factory, spot) == (Decimal(rating or 0).quantize(Decimal("0.01")), 1)


def test_reviews_of_one_listing_arriving_together_are_all_counted_REV_R4(
    session_factory: sessionmaker[Session], spot: uuid.UUID
) -> None:
    ratings = [5, 4, 4, 3, 1, 5, 2, 5]
    drivers = [create_user(session_factory) for _ in ratings]
    bookings = [booking(session_factory, spot, user_id) for user_id in drivers]
    barrier = threading.Barrier(len(ratings))

    def submit(user_id: uuid.UUID, booking_id: uuid.UUID, rating: int) -> None:
        principal = Principal(user_id=user_id, roles=frozenset({Role.DRIVER}))
        with session_factory() as session:
            barrier.wait()
            review_service.submit(session, principal, booking_id, ReviewRequest(rating=rating))

    threads = [
        threading.Thread(target=submit, args=args)
        for args in zip(drivers, bookings, ratings, strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    average = (Decimal(sum(ratings)) / len(ratings)).quantize(Decimal("0.01"))
    assert rating_of(session_factory, spot) == (average, len(ratings))  # 3.63, 8


# ---------- REV-F3, F4: reading ----------


def test_a_listings_reviews_newest_first_with_first_names_REV_F3(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    frozen_clock: datetime,
    settings: Settings,
) -> None:
    names = ["Asha Rao", "Vikram", "  ", "Meera Nair"]
    ids = []
    for name, rating in zip(names, [5, 3, 4, 5], strict=True):
        user_id = create_user(session_factory, name=name)
        booking_id = booking(session_factory, spot, user_id)
        ids.append(review(client, bearer(settings, user_id), booking_id, rating).json()["id"])
        clock.advance(timedelta(minutes=1))
    page = client.get(f"{API}/listings/{spot}/reviews", params={"limit": 3}).json()
    assert [item["id"] for item in page["items"]] == ids[::-1][:3]
    assert [item["author"] for item in page["items"]] == ["Meera", "A driver", "Vikram"]
    assert "user_id" not in page["items"][0]
    assert (page["rating_avg"], page["rating_count"], page["total"]) == (4.25, 4, 4)
    assert page["distribution"] == [0, 0, 1, 1, 2]
    rest = client.get(f"{API}/listings/{spot}/reviews", params={"limit": 3, "offset": 3}).json()
    assert [item["id"] for item in rest["items"]] == [ids[0]]
    assert client.get(f"{API}/listings/{uuid.uuid4()}/reviews").status_code == 404


def test_a_listing_without_reviews_has_an_empty_summary_REV_F3(
    client: TestClient, spot: uuid.UUID
) -> None:
    page = client.get(f"{API}/listings/{spot}/reviews").json()
    assert page == {
        "listing_id": str(spot),
        "rating_avg": 0.0,
        "rating_count": 0,
        "distribution": [0, 0, 0, 0, 0],
        "items": [],
        "limit": 10,
        "offset": 0,
        "total": 0,
    }


def test_host_ratings_are_weighted_by_review_count_REV_F4(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    host_id: uuid.UUID,
    spot: uuid.UUID,
) -> None:
    other = insert_listing(session_factory, host_id, LAT + 0.01, LNG, capacity=5)
    insert_listing(session_factory, host_id, LAT + 0.02, LNG)  # never reviewed
    for listing_id, rating in [(spot, 5), (other, 2), (other, 2), (other, 2)]:
        user_id = create_user(session_factory)
        booking_id = booking(session_factory, listing_id, user_id)
        assert review(client, bearer(settings, user_id), booking_id, rating).status_code == 201
    ratings = client.get(f"{API}/hosts/{host_id}/ratings").json()
    # (5 + 2 + 2 + 2) / 4 = 2.75, not the average of the two listings' averages (3.5).
    assert ratings == {
        "host_id": str(host_id),
        "rating_avg": 2.75,
        "rating_count": 4,
        "listings_rated": 2,
    }
    fresh = insert_host(session_factory)
    assert client.get(f"{API}/hosts/{fresh}/ratings").json()["rating_count"] == 0
    assert client.get(f"{API}/hosts/{uuid.uuid4()}/ratings").status_code == 404


# ---------- REV-F5, R4: reports and moderation ----------


def test_reports_then_hiding_and_restoring_recompute_the_rating_REV_F5_R4(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    admin: dict[str, str],
    spot: uuid.UUID,
) -> None:
    rude = review(client, driver, booking(session_factory, spot, driver_id), 1, comment="Awful!!")
    rude_id = rude.json()["id"]
    other_id = create_user(session_factory)
    other = review(client, bearer(settings, other_id), booking(session_factory, spot, other_id), 5)
    assert other.status_code == 201
    assert rating_of(session_factory, spot) == (Decimal("3.00"), 2)

    host_headers = bearer(settings, create_user(session_factory, roles=("HOST",)))
    url = f"{API}/reviews/{rude_id}/report"
    first = client.post(url, headers=host_headers, json={"reason": "Abusive language"})
    assert first.status_code == 200
    again = client.post(url, headers=host_headers, json={"reason": "Still abusive"})
    assert again.json()["id"] == first.json()["id"]  # one report per user
    own = client.post(url, headers=driver, json={"reason": "Changed my mind"})
    assert own.status_code == 403
    assert client.post(url, json={"reason": "Abusive"}).status_code == 401
    assert client.post(url, headers=host_headers, json={"reason": "no"}).status_code == 422

    queue = client.get(f"{API}/admin/review-reports", headers=admin).json()
    assert [item["id"] for item in queue["items"]] == [first.json()["id"]]
    assert queue["items"][0]["review"]["comment"] == "Awful!!"
    assert client.get(f"{API}/admin/review-reports", headers=driver).status_code == 403

    moderate = f"{API}/admin/reviews/{rude_id}/moderate"
    assert (
        client.post(moderate, headers=driver, json={"action": "hide", "reason": "x"}).status_code
        == 403
    )
    assert client.post(moderate, headers=admin, json={"action": "hide"}).status_code == 422
    hidden = client.post(moderate, headers=admin, json={"action": "hide", "reason": "Abusive"})
    assert hidden.json()["status"] == "HIDDEN"
    assert rating_of(session_factory, spot) == (Decimal("5.00"), 1)
    public = client.get(f"{API}/listings/{spot}/reviews").json()
    assert [item["id"] for item in public["items"]] == [other.json()["id"]]
    assert client.post(url, headers=host_headers, json={"reason": "Abusive"}).status_code == 404
    assert client.get(f"{API}/admin/review-reports", headers=admin).json()["items"] == []
    resolved = client.get(
        f"{API}/admin/review-reports", headers=admin, params={"status": "RESOLVED"}
    ).json()["items"]
    assert [item["status"] for item in resolved] == ["RESOLVED"]
    assert resolved[0]["resolved_by"] is not None
    mine = client.get(f"{API}/reviews/mine", headers=driver).json()["items"]
    assert mine[0]["status"] == "HIDDEN"  # the author still sees it, marked hidden

    restored = client.post(
        moderate, headers=admin, json={"action": "restore", "reason": "Appeal accepted"}
    )
    assert restored.json()["status"] == "VISIBLE"
    assert rating_of(session_factory, spot) == (Decimal("3.00"), 2)
    with session_factory() as session:
        audits = session.execute(
            select(AuditLog.action, AuditLog.before, AuditLog.after)
            .where(AuditLog.entity_id == rude_id)
            .order_by(AuditLog.id)
        ).all()
        reports = session.scalars(select(ReviewReport.status)).all()
    assert [(action, before["status"], after["status"]) for action, before, after in audits] == [
        ("review.hide", "VISIBLE", "HIDDEN"),
        ("review.restore", "HIDDEN", "VISIBLE"),
    ]
    assert audits[0][2]["reason"] == "Abusive"
    assert audits[0][2]["reports_resolved"] == 1
    assert reports == ["RESOLVED"]
    unknown = f"{API}/admin/reviews/{uuid.uuid4()}/moderate"
    assert (
        client.post(unknown, headers=admin, json={"action": "hide", "reason": "x" * 3}).status_code
        == 404
    )
