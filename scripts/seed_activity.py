"""Seeded activity and the demo accounts (spec 21.1, Gate 9c; DECISIONS D84). `make seed`
runs this after the hosts and listings of `scripts/seed.py`.

* Demo accounts: one admin, the demo host (verified, with a listing in Bandra Kurla Complex, a
  gate and a scanner whose key is printed once) and the demo driver. Like every seed account
  they cannot sign in until `make demo` sets their password (DECISIONS D85).
* About 50 drivers and four weeks of activity, replayed through the real services with the
  clock set back (`app.core.clock.freeze`): bookings paid, entered and left (some late, with
  their late fee), cancelled with their refund, never paid, refused by the card or never used;
  reviews and a report; three disputes; the weekly host payouts; and the behaviour that raises
  risk flags. Then today: monthly bookings parked now, bookings for the coming days and one hold
  waiting for payment. Payments, ledger entries, passes, access logs, earnings and flags agree
  because the code that writes them in use wrote them here.
* The worker must not run meanwhile (`make seed` stops and restarts it): the seed processes the
  outbox itself, at the replayed time. The history sends no email or text message: the seed
  leaves out the notification handlers, so Mailpit shows only what happens in a demo.
* Audit rows take their time from the database, so they show when the seed wrote them.
* Runs once: when seeded drivers already have bookings it only reports. Everything is synthetic
  (names, comments, addresses), as in the rest of the seed (DECISIONS D31).
"""

import json
import random
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from functools import partial
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.audit import RequestMeta
from app.core.auth import Principal, Role
from app.core.config import Settings
from app.core.crypto import FieldCipher
from app.core.db import make_session_factory
from app.core.errors import AppError
from app.core.jobs import claim_period
from app.core.outbox import HandlerRegistry, OutboxDispatcher
from app.core.platform_config import BOOKING_TIMEZONE
from app.modules.access import handlers as access_handlers
from app.modules.access import service as access_service
from app.modules.access.schemas import ScanRequest
from app.modules.booking import handlers as booking_handlers
from app.modules.booking import service as booking_service
from app.modules.booking.pricing import add_months
from app.modules.booking.schemas import CreateBookingRequest
from app.modules.dispute import service as dispute_service
from app.modules.dispute.schemas import OpenDisputeRequest, UpdateDisputeRequest
from app.modules.earnings import service as earnings_service
from app.modules.earnings.providers import make_payout_provider
from app.modules.geo import handlers as geo_handlers
from app.modules.geo.cache import GeoCache
from app.modules.host.models import Host
from app.modules.identity.models import User, UserRole
from app.modules.identity.passwords import hash_password
from app.modules.listing import handlers as listing_handlers
from app.modules.listing.models import ParkingSpot
from app.modules.payment import handlers as payment_handlers
from app.modules.payment import service as payment_service
from app.modules.payment.providers import make_payment_provider
from app.modules.payment.providers.mock import MockGateway, MockProvider
from app.modules.payment.service import PaymentPolicy
from app.modules.review import service as review_service
from app.modules.review.schemas import ReportRequest, ReviewRequest
from app.modules.risk import handlers as risk_handlers
from app.worker import WEEKLY_PAYOUTS, WEEKLY_PAYOUTS_JOB
from scripts.seed import NAMESPACE, SEEDED_AT

LOCAL = ZoneInfo(BOOKING_TIMEZONE)
SEED_META = RequestMeta(request_id="seed")
RANDOM_SEED = 20261212
DAYS = 28

DEMO_ADMIN_EMAIL = "demo.admin@parkease.test"
DEMO_HOST_EMAIL = "demo.host@parkease.test"
DEMO_DRIVER_EMAIL = "demo.driver@parkease.test"
DEMO_EMAILS = (DEMO_ADMIN_EMAIL, DEMO_HOST_EMAIL, DEMO_DRIVER_EMAIL)
DEMO_GATE = "Main gate"
DEMO_SCANNER = "Guard phone"


def _id(kind: str, index: int) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"parkease-seed:{kind}:{index}")


DEMO_ADMIN_ID = _id("demo-admin", 1)
DEMO_HOST_USER_ID = _id("demo-host-user", 1)
DEMO_HOST_ID = _id("demo-host", 1)
DEMO_DRIVER_ID = _id("demo-driver", 1)
DEMO_LISTING_ID = _id("demo-listing", 1)
# Where OpenStreetMap places "Bandra Kurla Complex" (19.0607, 72.8547), 40 m off, so a search
# for that name lists the demo listing first (docs/DEMO.md).
DEMO_LOCATION = (19.0610, 72.8550)

FIRST_NAMES = (
    "Aarav", "Ananya", "Vivaan", "Diya", "Aditya", "Saanvi", "Arjun", "Myra", "Ishaan", "Anika",
    "Kabir", "Navya", "Reyansh", "Ira", "Vihaan", "Sara", "Farhan", "Zoya", "Joseph", "Maria",
    "Gurpreet", "Harleen", "Tenzin", "Lalita", "Nikhil", "Meera", "Karan", "Pooja", "Rahul",
    "Sneha", "Imran", "Ayesha", "Siddharth", "Tanvi", "Yash", "Kavya", "Dev", "Riya", "Aman",
    "Nisha", "Varun", "Shreya", "Om", "Esha", "Neil", "Tara", "Rehan", "Alia", "Kunal", "Anjali",
)  # fmt: skip
LAST_NAMES = (
    "Shah", "Patel", "Iyer", "Nair", "Kulkarni", "Deshpande", "Khan", "Sheikh", "D'Souza",
    "Fernandes", "Singh", "Kaur", "Reddy", "Rao", "Joshi", "Mehta", "Gupta", "Menon", "Pillai",
    "Bose", "Chatterjee", "Pawar", "Jadhav", "Gill", "Ansari",
)  # fmt: skip

COMMENTS = {
    5: (
        "Easy to find and the guard was helpful.",
        "Clean, well lit and exactly where the map said.",
        "Smooth entry with the pass. Will book again.",
        "Perfect for office days.",
        None,
    ),
    4: (
        "Good spot, a little tight for an SUV.",
        "Easy entry; the ramp is steep.",
        "Fine, and cheaper than the mall.",
        None,
    ),
    3: ("The entrance is hard to find at night.", "Okay for the price.", None),
    2: ("The space was narrower than the photos suggested.",),
    1: ("Another car was in my space when I arrived.",),
}

Fate = Literal[
    "completed", "late", "cancelled", "no_show", "expired", "failed", "parked", "upcoming", "hold"
]
FATES: tuple[tuple[Fate, int], ...] = (
    ("completed", 64),
    ("late", 9),
    ("cancelled", 10),
    ("no_show", 4),
    ("expired", 8),
    ("failed", 5),
)


@dataclass(frozen=True)
class PoolListing:
    id: uuid.UUID
    vehicles: tuple[str, ...]
    capacity: int
    monthly: bool

    @property
    def vehicle(self) -> str:
        return "CAR" if "CAR" in self.vehicles else self.vehicles[0]


@dataclass
class Story:
    """One booking's life, written before it is played."""

    driver: uuid.UUID
    listing: PoolListing
    created_at: datetime
    start: datetime
    end: datetime
    fate: Fate
    booking_type: str = "HOURLY"
    booking_id: uuid.UUID | None = None
    entered: bool = False
    left_at: datetime | None = None
    review: tuple[int, str | None] | None = None
    review_id: uuid.UUID | None = None


@dataclass(order=True)
class Step:
    when: datetime
    order: int
    run: Callable[[], object] = field(compare=False)


@dataclass(frozen=True)
class ActivityReport:
    seeded: bool  # False: it was there already, nothing was added
    bookings: dict[str, int]
    reviews: int
    disputes: dict[str, int]
    risk_flags: int
    payouts: int
    scanner_key: str | None  # the demo gate's scanner key, only when just made
    refused: dict[str, int]  # steps the services refused, by reason


@dataclass(frozen=True)
class Played:
    scanner_key: str | None
    refused: Counter[str]


# ---------- accounts and the demo listing ----------


def _unusable() -> str:
    return hash_password(uuid.uuid4().hex + uuid.uuid4().hex)  # nobody knows it: no sign-in


def driver_ids(count: int) -> list[uuid.UUID]:
    return [_id("driver-user", index) for index in range(1, count + 1)]


def _accounts(drivers: int) -> tuple[list[dict[str, object]], list[tuple[uuid.UUID, str]]]:
    unusable = _unusable()
    users: list[dict[str, object]] = [
        {"id": DEMO_ADMIN_ID, "name": "Demo admin", "email": DEMO_ADMIN_EMAIL},
        {"id": DEMO_HOST_USER_ID, "name": "Kavya Iyer", "email": DEMO_HOST_EMAIL},
        {"id": DEMO_DRIVER_ID, "name": "Rohan Mehta", "email": DEMO_DRIVER_EMAIL},
    ]
    roles: list[tuple[uuid.UUID, str]] = [
        (DEMO_ADMIN_ID, "ADMIN"),
        (DEMO_HOST_USER_ID, "DRIVER"),
        (DEMO_HOST_USER_ID, "HOST"),
        (DEMO_DRIVER_ID, "DRIVER"),
    ]
    for index, user_id in enumerate(driver_ids(drivers), start=1):
        first = FIRST_NAMES[(index - 1) % len(FIRST_NAMES)]
        name = f"{first} {LAST_NAMES[index * 7 % len(LAST_NAMES)]}"
        users.append(
            {"id": user_id, "name": name, "email": f"seed-driver-{index:02d}@seed.parkease.invalid"}
        )
        roles.append((user_id, "DRIVER"))
    for user in users:
        user["password_hash"] = unusable
        user["created_at"] = SEEDED_AT - timedelta(days=90)
    return users, roles


def _demo_host(cipher: FieldCipher) -> dict[str, object]:
    bank = {
        "account_holder_name": "Kavya Iyer",
        "account_number": "910000000001",
        "ifsc": "SEED0000001",
    }
    return {
        "id": DEMO_HOST_ID,
        "user_id": DEMO_HOST_USER_ID,
        "verification_status": "VERIFIED",
        "identity_number_enc": cipher.encrypt("SEEDID900001"),
        "bank_account_reference_enc": cipher.encrypt(
            json.dumps(bank, sort_keys=True, separators=(",", ":"))
        ),
        "ownership_declaration": True,
        "ownership_declaration_text": "Synthetic demo host: manages the building's parking.",
        "verified_at": SEEDED_AT - timedelta(days=60),
    }


def _demo_listing() -> dict[str, object]:
    lat, lng = DEMO_LOCATION
    return {
        "id": DEMO_LISTING_ID,
        "host_id": DEMO_HOST_ID,
        "title": "Covered basement parking near the BKC main road",
        "description": (
            "4 covered spaces for cars and SUVs in an office basement, two minutes from the main "
            "road. A guard checks every pass at the gate, day and night."
        ),
        "location": f"SRID=4326;POINT({lng} {lat})",
        "place_ref": None,
        "formatted_address": "Plot C-12, G Block, Bandra Kurla Complex, Mumbai 400051",
        "address_components": {
            "street": "G Block",
            "area": "Bandra Kurla Complex",
            "city": "Mumbai",
            "postcode": "400051",
            "state": "Maharashtra",
        },
        "price_hourly_paise": 6000,
        "price_daily_paise": 45000,
        "price_monthly_paise": 900000,
        "parking_type": "COVERED",
        "supported_vehicle_types": ["CAR", "SUV"],
        "features": ["CCTV", "LIGHTING", "GUARD", "GATED_ACCESS", "COVERED"],
        "capacity": 4,
        "is_active": True,
        "verification_status": "VERIFIED",
        "moderation_reason": None,
        "created_at": SEEDED_AT - timedelta(days=59),
    }


def ensure_demo_accounts(engine: Engine, cipher: FieldCipher, drivers: int) -> bool:
    """The demo accounts, the demo listing and the seed drivers; returns whether the demo
    listing is new."""
    users, roles = _accounts(drivers)
    with engine.begin() as connection:
        connection.execute(pg_insert(User).values(users).on_conflict_do_nothing())
        connection.execute(
            pg_insert(UserRole)
            .values([{"user_id": u, "role": r} for u, r in roles])
            .on_conflict_do_nothing()
        )
        connection.execute(pg_insert(Host).values(_demo_host(cipher)).on_conflict_do_nothing())
        new = connection.execute(
            pg_insert(ParkingSpot)
            .values(_demo_listing())
            .on_conflict_do_nothing()
            .returning(ParkingSpot.id)
        ).first()
    return new is not None


# ---------- replaying activity ----------


class _InProcessWebhooks:
    """The mock provider's webhooks, delivered to the Payment module in this process (at the
    replayed time) instead of over HTTP."""

    def __init__(
        self, sessions: sessionmaker[Session], provider: MockProvider, policy: PaymentPolicy
    ):
        self._sessions = sessions
        self._provider = provider
        self._policy = policy

    def post(self, path: str, body: bytes, headers: dict[str, str]) -> int:
        with self._sessions() as session:
            try:
                payment_service.handle_webhook(
                    session, self._provider, headers, body, policy=self._policy
                )
            except AppError as exc:
                return exc.status_code
        return 200


class Replay:
    def __init__(self, engine: Engine, settings: Settings, cache: GeoCache | None) -> None:
        self.sessions = make_session_factory(engine)
        provider = make_payment_provider(settings)
        if not isinstance(provider, MockProvider):
            raise SystemExit("The seeded activity needs PAYMENT_PROVIDER=mock.")
        self.provider = provider
        self.gateway = MockGateway(
            provider,
            _InProcessWebhooks(self.sessions, provider, settings.payment_policy),
            settings.payment_policy,
        )
        self.payouts = make_payout_provider(settings)
        self.keys = access_service.QrKeys.from_settings(settings)
        registry = HandlerRegistry()  # every module's handlers but Notification's (see above)
        listing_handlers.register(registry)
        booking_handlers.register(registry)
        payment_handlers.register(registry)
        access_handlers.register(registry, settings.qr_active_kid)
        risk_handlers.register(registry)
        geo_handlers.register(registry, cache or GeoCache(None, nearby_ttl_seconds=60))
        self.dispatcher = OutboxDispatcher(
            self.sessions, registry, max_attempts=settings.outbox_max_attempts
        )
        self.scanners: dict[uuid.UUID, str] = {}
        self.outcomes: Counter[str] = Counter()

    # The clock and the outbox

    def at(self, when: datetime) -> None:
        clock.freeze(when)

    def drain(self) -> None:
        while self.dispatcher.run_batch(max_events=500):
            pass

    def job(self, work: Callable[[Session], object]) -> None:
        with self.sessions() as session:
            work(session)
            session.commit()

    def weekly_payouts(self) -> None:
        """The worker's weekly payout run, recorded as that week's run (`job_runs`), so the
        worker does not run it again for the week when it starts."""
        period = WEEKLY_PAYOUTS(clock.now())
        if period is not None:
            with self.sessions() as session:
                claim_period(session, WEEKLY_PAYOUTS_JOB, period)
                session.commit()
        with self.sessions() as session:
            earnings_service.process_payouts(session, self.payouts)

    # What people do

    def principal(self, user_id: uuid.UUID, role: Role = Role.DRIVER) -> Principal:
        return Principal(user_id, frozenset({role}))

    def scanner_key(self, listing_id: uuid.UUID) -> str:
        if listing_id not in self.scanners:
            with self.sessions() as session:
                self.scanners[listing_id] = access_service.create_scanner_for_listing(
                    session, listing_id, DEMO_GATE, DEMO_SCANNER
                ).api_key
        return self.scanners[listing_id]

    def book(self, story: Story) -> None:
        data = CreateBookingRequest(
            listing_id=story.listing.id,
            booking_type=story.booking_type,
            start_time=story.start,
            end_time=story.end,
            vehicle_type=story.listing.vehicle,
        )
        try:
            with self.sessions() as session:
                created = booking_service.create_booking(
                    session,
                    self.principal(story.driver),
                    data,
                    uuid.uuid4().hex,
                    SEED_META,
                    open_payment=partial(
                        payment_service.open_booking_payment, provider=self.provider.name
                    ),
                )
        except AppError as exc:
            self.outcomes[f"booking refused: {exc.code}"] += 1
            return
        story.booking_id = uuid.UUID(created.body["id"])

    def pay(self, story: Story, outcome: Literal["success", "failure"] = "success") -> None:
        if story.booking_id is None:
            return
        with self.sessions() as session:
            intent = payment_service.create_intent(
                session,
                self.principal(story.driver),
                self.provider,
                story.booking_id,
                mock_gateway=True,
            )
        if intent.provider_transaction_id is None:  # the mock always gives one
            raise RuntimeError("The mock provider gave no transaction id.")
        with self.sessions() as session:
            payment_service.complete_mock_payment(
                session, self.gateway, intent.provider_transaction_id, outcome
            )

    def scan(self, story: Story, action: Literal["ENTRY", "EXIT"]) -> bool:
        if story.booking_id is None or (action == "EXIT" and not story.entered):
            return False
        key = self.scanner_key(story.listing.id)
        with self.sessions() as session:
            token = access_service.get_pass(
                session, self.principal(story.driver), story.booking_id, self.keys
            ).token
        with self.sessions() as session:
            scanner = self._scanner(session, key)
            result = access_service.scan(
                session,
                scanner,
                ScanRequest(token=token, action=action, request_id=uuid.uuid4()),
                self.keys,
                SEED_META,
            )
        if not result.access_granted:
            self.outcomes[f"{action.lower()} refused: {result.reason}"] += 1
            return False
        if action == "ENTRY":
            story.entered = True
        else:
            story.left_at = clock.now()
        return True

    @staticmethod
    def _scanner(session: Session, key: str) -> access_service.ScannerContext:
        scanner = access_service.device_for_key(session, key)
        if scanner is None:  # made by this replay a moment ago
            raise RuntimeError("The seeded scanner is missing.")
        return scanner

    def bad_scan(self, listing_id: uuid.UUID) -> None:
        key = self.scanner_key(listing_id)
        with self.sessions() as session:
            scanner = self._scanner(session, key)
            access_service.scan(
                session,
                scanner,
                ScanRequest(token="not-a-pass", action="ENTRY", request_id=uuid.uuid4()),  # noqa: S106 (an unreadable pass, on purpose)
                self.keys,
                SEED_META,
            )

    def cancel(self, story: Story) -> None:
        if story.booking_id is None:
            return
        with self.sessions() as session:
            booking_service.cancel_booking(
                session, self.principal(story.driver), story.booking_id, None, SEED_META
            )

    def write_review(self, story: Story) -> None:
        if story.booking_id is None or story.left_at is None or story.review is None:
            return
        rating, comment = story.review
        with self.sessions() as session:
            review = review_service.submit(
                session,
                self.principal(story.driver),
                story.booking_id,
                ReviewRequest(rating=rating, comment=comment),
            )
        story.review_id = review.id

    def report(self, story: Story, by: uuid.UUID, reason: str) -> None:
        if story.review_id is None:
            return
        with self.sessions() as session:
            review_service.report(
                session, self.principal(by), story.review_id, ReportRequest(reason=reason)
            )


# ---------- the stories ----------


def _local(day: datetime, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day.astimezone(LOCAL).date(), time(hour, minute), LOCAL).astimezone(UTC)


def _rating(rng: random.Random) -> tuple[int, str | None]:
    rating = rng.choices((5, 4, 3, 2, 1), weights=(45, 35, 12, 5, 3))[0]
    return rating, rng.choice(COMMENTS[rating])


def _story(
    rng: random.Random,
    now: datetime,
    day: int,
    driver: uuid.UUID,
    listing: PoolListing,
    fate: Fate,
) -> Story:
    start = _local(now - timedelta(days=day), rng.randint(7, 20), rng.choice((0, 15, 30, 45)))
    end = start + timedelta(hours=rng.choice((1, 1, 2, 2, 2, 3, 4, 6)))
    lead = timedelta(minutes=rng.choice((20, 45, 90, 180, 600, 1440, 2880)))
    story = Story(driver, listing, start - lead, start, end, fate)
    if fate in ("completed", "late") and rng.random() < 0.55:
        story.review = _rating(rng)
    return story


class Plan:
    """The steps of every story, in time order."""

    def __init__(self, replay: Replay, now: datetime) -> None:
        self.replay = replay
        self.now = now
        self.steps: list[Step] = []
        self.order = 0

    def add(self, when: datetime, run: Callable[[], object]) -> None:
        if when <= self.now:
            self.order += 1
            self.steps.append(Step(when, self.order, run))

    def story(self, rng: random.Random, story: Story) -> None:
        r = self.replay
        self.add(story.created_at, partial(r.book, story))
        paid_at = story.created_at + timedelta(minutes=2)
        if story.fate == "hold":
            return
        if story.fate == "expired":
            self.add(
                story.created_at + timedelta(minutes=11),
                partial(r.job, booking_service.expire_holds),
            )
            return
        if story.fate == "failed":
            self.add(paid_at, partial(r.pay, story, "failure"))
            return
        self.add(paid_at, partial(r.pay, story))
        if story.fate == "upcoming":
            return
        if story.fate == "cancelled":
            room = max((story.start - paid_at) / timedelta(minutes=1) - 10, 1)
            cancel_at = paid_at + timedelta(minutes=5 + rng.uniform(0, room))
            self.add(cancel_at, partial(r.cancel, story))
            self.add(
                cancel_at + timedelta(minutes=1),
                partial(r.job, partial(payment_service.process_refunds, provider=r.provider)),
            )
            return
        if story.fate == "no_show":
            self.add(
                story.end + timedelta(hours=24, minutes=5),
                partial(r.job, booking_service.mark_no_shows),
            )
            return
        self.add(
            story.start + timedelta(minutes=rng.randint(0, 15)), partial(r.scan, story, "ENTRY")
        )
        if story.fate == "parked":
            return
        if story.fate == "late":
            left = story.end + timedelta(minutes=10 + rng.randint(5, 50))
        else:
            left = story.end - timedelta(minutes=rng.randint(0, 20))
        self.add(left, partial(r.scan, story, "EXIT"))
        if story.fate == "late":
            self.add(
                left + timedelta(minutes=2),
                partial(r.job, partial(payment_service.collect_penalties, provider=r.provider)),
            )
        if story.review is not None:
            self.add(left + timedelta(hours=rng.uniform(2, 48)), partial(r.write_review, story))

    def run(self) -> None:
        for step in sorted(self.steps):
            self.replay.at(step.when)
            step.run()
            self.replay.drain()


def _pool(engine: Engine, size: int) -> list[PoolListing]:
    lat, lng = DEMO_LOCATION
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT id, supported_vehicle_types, capacity, price_monthly_paise IS NOT NULL "
                "FROM parking_spots WHERE is_active AND verification_status = 'VERIFIED' "
                "AND price_hourly_paise IS NOT NULL AND host_id <> :demo_host "
                "AND 'CAR' = ANY(supported_vehicle_types) "
                "ORDER BY ST_Distance(location::geography, "
                "ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography), id LIMIT :size"
            ),
            {"demo_host": DEMO_HOST_ID, "lat": lat, "lng": lng, "size": size},
        ).all()
    return [PoolListing(row[0], tuple(row[1]), row[2], row[3]) for row in rows]


def demo_pool_listing() -> PoolListing:
    return PoolListing(DEMO_LISTING_ID, ("CAR", "SUV"), 4, True)


def _already_seeded(engine: Engine, drivers: list[uuid.UUID]) -> bool:
    with engine.connect() as connection:
        return bool(
            connection.scalar(
                text("SELECT EXISTS (SELECT 1 FROM bookings WHERE user_id = ANY(:ids))"),
                {"ids": [*drivers, DEMO_DRIVER_ID]},
            )
        )


def _mondays(start: datetime, end: datetime) -> Iterator[datetime]:
    day = start.astimezone(LOCAL).date()
    while day <= end.astimezone(LOCAL).date():
        if day.weekday() == 0:
            yield datetime.combine(day, time(10, 5), LOCAL).astimezone(UTC)
        day += timedelta(days=1)


def play(
    engine: Engine,
    settings: Settings,
    cache: GeoCache | None,
    *,
    now: datetime,
    days: int = DAYS,
    drivers: int = 50,
    per_day: tuple[int, int] = (6, 10),
) -> Played:
    """Replay `days` of activity up to `now`."""
    rng = random.Random(RANDOM_SEED)  # noqa: S311 (synthetic data, reproducible on purpose)
    replay = Replay(engine, settings, cache)
    plan = Plan(replay, now)
    if drivers < 8:
        raise ValueError("The activity needs at least 8 drivers.")
    people = driver_ids(drivers)
    regulars = people[:-4]  # the last four act out the risk rules

    def regular(index: int) -> uuid.UUID:
        return regulars[index % len(regulars)]

    demo = demo_pool_listing()
    pool = _pool(engine, 24) or [demo]
    monthly_pool = [listing for listing in pool if listing.monthly]
    stories: list[Story] = []

    def listing_for(index: int) -> PoolListing:
        return demo if rng.random() < 0.35 else pool[index % len(pool)]

    # Four weeks of ordinary days; the demo driver among the drivers now and then.
    for day in range(days, 0, -1):
        for _ in range(rng.randint(*per_day)):
            driver = DEMO_DRIVER_ID if rng.random() < 0.04 else rng.choice(regulars)
            pick = rng.choices([f for f, _ in FATES], weights=[w for _, w in FATES])[0]
            stories.append(_story(rng, now, day, driver, listing_for(rng.randint(0, 999)), pick))
    # The demo driver's own history: a visit, a late exit (fee collected) and a cancellation.
    own: tuple[tuple[int, Fate], ...] = (
        (min(days, 9), "completed"),
        (min(days, 5), "late"),
        (min(days, 3), "cancelled"),
    )
    for day, fate in own:
        story = _story(rng, now, day, DEMO_DRIVER_ID, demo, fate)
        if fate == "completed":
            story.review = (5, "Easy to find and the guard was helpful.")
        stories.append(story)

    # Behaviour the risk rules notice (spec 8.14), by the last four drivers.
    duplicate, failing, canceller, _ = people[-4:]
    when = _local(now - timedelta(days=min(days, 8)), 18)
    for minutes in (0, 2, 4):  # the same booking three times in a few minutes
        story = Story(
            duplicate,
            demo,
            when + timedelta(minutes=minutes),
            when + timedelta(hours=3),
            when + timedelta(hours=5),
            "expired" if minutes else "completed",
        )
        stories.append(story)
    when = _local(now - timedelta(days=min(days, 11)), 21)
    for minutes in (0, 6, 12):  # three cards refused in half an hour
        start = when + timedelta(hours=12)
        stories.append(
            Story(
                failing,
                pool[minutes % len(pool)],
                when + timedelta(minutes=minutes),
                start,
                start + timedelta(hours=2),
                "failed",
            )
        )
    for day in range(min(days, 16), min(days, 16) - 6, -1):  # books, then mostly cancels
        habit: Fate = "cancelled" if day % 3 else "completed"
        stories.append(_story(rng, now, max(day, 1), canceller, pool[day % len(pool)], habit))
    plan_bad_scans = _local(now - timedelta(days=min(days, 6)), 22, 10)
    for minutes in range(5):  # five unreadable passes at the demo gate within minutes
        plan.add(
            plan_bad_scans + timedelta(minutes=minutes), partial(replay.bad_scan, DEMO_LISTING_ID)
        )

    # Today: monthly parkers inside now, bookings for the coming days, one hold being paid.
    for index, day_ago in enumerate((4, 9, 13)):
        listing = (
            demo if index == 0 or not monthly_pool else monthly_pool[index % len(monthly_pool)]
        )
        start = _local(now - timedelta(days=min(days, day_ago)), 8)
        story = Story(
            regular(index),
            listing,
            start - timedelta(days=1),
            start,
            add_months(start, 1),
            "parked",
            "MONTHLY",
        )
        stories.append(story)
    for index in range(10):
        start = _local(now + timedelta(days=1 + index % 6), rng.randint(8, 19))
        created = now - timedelta(hours=rng.randint(1, 36))
        listing = demo if index % 3 == 0 else pool[index % len(pool)]
        driver = DEMO_DRIVER_ID if index == 0 else regular(10 + index)
        stories.append(
            Story(driver, listing, created, start, start + timedelta(hours=2), "upcoming")
        )
    start = _local(now + timedelta(days=2), 11)
    stories.append(
        Story(
            regular(30),
            pool[0],
            now - timedelta(minutes=3),
            start,
            start + timedelta(hours=1),
            "hold",
        )
    )

    for story in stories:
        plan.story(rng, story)

    # Mondays: the weekly host payouts.
    for monday in _mondays(now - timedelta(days=days), now):
        plan.add(monday, replay.weekly_payouts)

    _disputes_and_reports(plan, replay, stories, regulars, now)
    try:
        replay.scanner_key(DEMO_LISTING_ID)  # the demo gate exists before anything happens
        plan.run()
        replay.at(now)
        replay.drain()
    finally:
        clock.unfreeze()
    return Played(replay.scanners.get(DEMO_LISTING_ID), replay.outcomes)


def _disputes_and_reports(
    plan: Plan, replay: Replay, stories: list[Story], drivers: list[uuid.UUID], now: datetime
) -> None:
    """Three disputes (one waiting, one being reviewed, one settled with a refund of half the
    booking) on recent completed bookings, and one review reported by another driver."""
    recent = [
        s
        for s in stories
        if s.fate == "completed"
        and s.listing.id == DEMO_LISTING_ID
        and now - timedelta(days=6) < s.end < now - timedelta(days=1)
    ]
    cases: tuple[tuple[str, str, str | None], ...] = (
        (
            "driver",
            "I was charged for the whole booking but the gate stayed locked for the first "
            "half hour.",
            "RESOLVED",
        ),
        (
            "host",
            "The car stayed long after the booking and blocked another driver's space.",
            "UNDER_REVIEW",
        ),
        ("driver", "My pass was refused at the gate although the booking was paid.", None),
    )
    for story, (side, reason, answer) in zip(recent, cases, strict=False):
        case = _Dispute(replay, story, side, reason, answer)
        plan.add(story.end + timedelta(hours=6), case.open)
        if answer is not None:
            plan.add(story.end + timedelta(hours=26), case.answer)

    # The review is written within 49 hours of the end (Plan.story); the report comes after.
    report_delay = timedelta(days=2, hours=3)
    reviewed = [
        s
        for s in stories
        if s.review is not None and s.review[0] <= 2 and s.end + report_delay < now
    ]
    if reviewed:
        target = max(reviewed, key=lambda s: s.end)
        reporter = next(d for d in drivers if d != target.driver)  # never the author
        plan.add(
            target.end + report_delay,
            partial(
                replay.report,
                target,
                reporter,
                "This review is about another building, not this space.",
            ),
        )


@dataclass
class _Dispute:
    replay: Replay
    story: Story
    side: str
    reason: str
    answer_status: str | None
    dispute_id: uuid.UUID | None = None

    def open(self) -> None:
        story = self.story
        if story.booking_id is None or story.left_at is None:
            return
        by = (
            self.replay.principal(story.driver)
            if self.side == "driver"
            else self.replay.principal(DEMO_HOST_USER_ID, Role.HOST)
        )
        with self.replay.sessions() as session:
            self.dispute_id = dispute_service.open_dispute(
                session, by, story.booking_id, OpenDisputeRequest(reason=self.reason)
            ).id

    def answer(self) -> None:
        if self.dispute_id is None or self.story.booking_id is None:
            return
        if self.answer_status == "RESOLVED":
            with self.replay.sessions() as session:
                cost = booking_service.payment_terms(session, self.story.booking_id).amount_paise
            request = UpdateDisputeRequest(
                status="RESOLVED",
                resolution="The guard confirmed the gate was locked at the start. Half the "
                "booking is refunded.",
                refund_paise=cost // 2,
            )
        else:
            request = UpdateDisputeRequest(status="UNDER_REVIEW")
        with self.replay.sessions() as session:
            dispute_service.update(
                session,
                self.replay.principal(DEMO_ADMIN_ID, Role.ADMIN),
                self.dispute_id,
                request,
                SEED_META,
            )


def _summary(engine: Engine, played: Played | None) -> ActivityReport:
    with engine.connect() as connection:
        bookings: dict[str, int] = {
            status: count
            for status, count in connection.execute(
                text("SELECT status, count(*) FROM bookings GROUP BY status ORDER BY status")
            ).all()
        }
        disputes: dict[str, int] = {
            status: count
            for status, count in connection.execute(
                text("SELECT status, count(*) FROM disputes GROUP BY status ORDER BY status")
            ).all()
        }
        reviews = connection.scalar(text("SELECT count(*) FROM reviews")) or 0
        flags = connection.scalar(text("SELECT count(*) FROM risk_flags")) or 0
        payouts = connection.scalar(text("SELECT count(*) FROM payouts")) or 0
    return ActivityReport(
        seeded=played is not None,
        bookings=bookings,
        reviews=reviews,
        disputes=disputes,
        risk_flags=flags,
        payouts=payouts,
        scanner_key=played.scanner_key if played else None,
        refused=dict(played.refused) if played else {},
    )


def seed_activity(
    engine: Engine,
    settings: Settings,
    cache: GeoCache | None = None,
    *,
    now: datetime | None = None,
    days: int = DAYS,
    drivers: int = 50,
    per_day: tuple[int, int] = (6, 10),
) -> ActivityReport:
    """The demo accounts and listing, then (once) the replayed activity."""
    cipher = FieldCipher.from_settings(settings)
    if ensure_demo_accounts(engine, cipher, drivers) and cache is not None:
        from scripts.seed import _cell  # the demo listing's search cell

        lat, lng = DEMO_LOCATION
        cache.bump(_cell(f"SRID=4326;POINT({lng} {lat})"))
    if _already_seeded(engine, driver_ids(drivers)):
        return _summary(engine, None)
    played = play(
        engine,
        settings,
        cache,
        now=(now or datetime.now(UTC)).replace(microsecond=0),
        days=days,
        drivers=drivers,
        per_day=per_day,
    )
    return _summary(engine, played)
