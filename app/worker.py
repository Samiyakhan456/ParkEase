"""Worker process: `python -m app.worker`.

Runs the outbox dispatcher (spec 6.4): claims due events with SKIP LOCKED, so several workers
can run side by side, and on SIGTERM/SIGINT finishes the event in flight before exiting
(spec 16.2). Periodic jobs run between batches: reservation expiry (AVAIL-R4), refund
payouts and payment reconciliation (spec 11.3/11.4), the scheduled jobs of Gate 7 later.
"""

import signal
import threading
from functools import partial
from types import FrameType

from app.core.config import Settings, get_settings
from app.core.db import make_engine, make_session_factory
from app.core.jobs import PeriodicJob
from app.core.logging import configure_logging, get_logger
from app.core.outbox import HandlerRegistry, OutboxDispatcher
from app.core.redis import make_redis
from app.modules.access import handlers as access_handlers
from app.modules.booking import handlers as booking_handlers
from app.modules.booking import service as booking_service
from app.modules.geo import handlers as geo_handlers
from app.modules.geo.cache import GeoCache
from app.modules.listing import handlers as listing_handlers
from app.modules.payment import handlers as payment_handlers
from app.modules.payment import service as payment_service
from app.modules.payment.providers import make_payment_provider

log = get_logger("app.worker")


def build_registry(
    geo_cache: GeoCache | None = None, *, qr_active_kid: str = "k1"
) -> HandlerRegistry:
    """Event handlers by topic. Modules register theirs here as they arrive (Notification,
    Risk, ...); events nobody handles yet are marked done. Without a cache (no Redis), the
    search-cache handlers do nothing."""
    registry = HandlerRegistry()
    listing_handlers.register(registry)
    booking_handlers.register(registry)
    payment_handlers.register(registry)
    access_handlers.register(registry, qr_active_kid)
    geo_handlers.register(registry, geo_cache or GeoCache(None, nearby_ttl_seconds=60))
    return registry


def build_jobs(settings: Settings) -> list[PeriodicJob]:
    provider = make_payment_provider(settings)
    return [
        PeriodicJob(
            "booking.expire_holds",
            settings.hold_expiry_interval_seconds,
            booking_service.expire_holds,
        ),
        PeriodicJob(
            "payment.process_refunds",
            settings.refund_interval_seconds,
            partial(payment_service.process_refunds, provider=provider),
        ),
        PeriodicJob(
            "payment.reconcile",
            settings.payment_reconcile_interval_seconds,
            payment_service.reconcile,
        ),
    ]


def run(settings: Settings, stop: threading.Event, registry: HandlerRegistry | None = None) -> None:
    engine = make_engine(settings.database_url)
    redis_client = make_redis(settings.redis_url)
    geo_cache = GeoCache(redis_client, nearby_ttl_seconds=settings.nearby_cache_ttl_seconds)
    session_factory = make_session_factory(engine)
    jobs = build_jobs(settings)
    dispatcher = OutboxDispatcher(
        session_factory,
        registry or build_registry(geo_cache, qr_active_kid=settings.qr_active_kid),
        max_attempts=settings.outbox_max_attempts,
    )
    log.info("worker.started", env=settings.env, poll_seconds=settings.worker_poll_seconds)
    try:
        while not stop.is_set():
            try:
                processed = dispatcher.run_batch(should_stop=stop.is_set)
            except Exception:  # the database may be briefly unavailable; keep the worker alive
                log.exception("worker.batch_failed")
                processed = 0
            for job in jobs:
                processed += job.run_if_due(session_factory)
            if processed == 0:
                stop.wait(settings.worker_poll_seconds)
    finally:
        engine.dispose()
        if redis_client is not None:
            redis_client.close()
        log.info("worker.stopped")


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stop = threading.Event()

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        log.info("worker.stopping", signal=signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    run(settings, stop)


if __name__ == "__main__":
    main()
