"""Worker process: `python -m app.worker`.

Runs the outbox dispatcher (spec 6.4): claims due events with SKIP LOCKED, so several workers
can run side by side, and on SIGTERM/SIGINT finishes the event in flight before exiting
(spec 16.2). Periodic jobs run between batches: reservation expiry (AVAIL-R4), refund
payouts and payment reconciliation (spec 11.3/11.4), late-fee collection (spec 11.5),
notification sending, the "starting soon" and overstay notices and the weekly host digest
(spec 8.13), the weekly host payouts and the sending of claimed ones (spec 8.12), and the
clean-up of expired idempotency keys (spec 13) and of old risk signals (spec 8.14).

It serves its own Prometheus metrics (`WORKER_METRICS_PORT`, spec 16.4) and every
`SAMPLE_SECONDS` samples the outbox lag and pings Redis (so `parkease_redis_up` stays current
even when no job needs Redis).
"""

import signal
import threading
import time
from collections.abc import Callable
from functools import partial
from types import FrameType
from wsgiref.simple_server import WSGIServer

from redis import Redis
from sqlalchemy.orm import Session, sessionmaker

from app.core import idempotency
from app.core.config import Settings, get_settings
from app.core.db import make_engine, make_session_factory
from app.core.jobs import PeriodicJob, weekly
from app.core.logging import configure_logging, get_logger
from app.core.messaging import Messenger, make_messenger
from app.core.metrics_server import start_metrics_server
from app.core.outbox import HandlerRegistry, OutboxDispatcher, measure_lag
from app.core.platform_config import BOOKING_TIMEZONE
from app.core.redis import make_redis, redis_status
from app.modules.access import handlers as access_handlers
from app.modules.booking import handlers as booking_handlers
from app.modules.booking import service as booking_service
from app.modules.earnings import service as earnings_service
from app.modules.earnings.providers import PayoutProvider, make_payout_provider
from app.modules.geo import handlers as geo_handlers
from app.modules.geo.cache import GeoCache
from app.modules.listing import handlers as listing_handlers
from app.modules.notification import handlers as notification_handlers
from app.modules.notification import service as notification_service
from app.modules.notification.channels import Channels, LogPushSender
from app.modules.payment import handlers as payment_handlers
from app.modules.payment import service as payment_service
from app.modules.payment.providers import make_payment_provider
from app.modules.risk import handlers as risk_handlers
from app.modules.risk import service as risk_service

log = get_logger("app.worker")

SAMPLE_SECONDS = 5.0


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
    notification_handlers.register(registry)
    risk_handlers.register(registry)
    geo_handlers.register(registry, geo_cache or GeoCache(None, nearby_ttl_seconds=60))
    return registry


# Weekly jobs, in India time (DECISIONS D68, D70).
WEEKLY_PAYOUTS = weekly(0, 10, BOOKING_TIMEZONE)  # Mondays from 10:00
WEEKLY_PAYOUTS_JOB = "earnings.weekly_payouts"
WEEKLY_DIGEST = weekly(0, 9, BOOKING_TIMEZONE)  # Mondays from 09:00


def _payouts(provider: PayoutProvider) -> Callable[[Session], int]:
    def work(session: Session) -> int:
        return earnings_service.process_payouts(session, provider).created

    return work


def _send_payouts(provider: PayoutProvider) -> Callable[[Session], int]:
    def work(session: Session) -> int:
        run = earnings_service.send_due(session, provider)
        return run.completed + run.failed

    return work


def build_jobs(
    settings: Settings,
    messenger: Messenger | None = None,
    payout_provider: PayoutProvider | None = None,
) -> list[PeriodicJob]:
    provider = make_payment_provider(settings)
    payouts = payout_provider or make_payout_provider(settings)
    channels = Channels(
        messenger=messenger or make_messenger(settings),
        push=LogPushSender(),
        public_base_url=settings.public_base_url,
    )
    return [
        PeriodicJob(
            "booking.expire_holds",
            settings.hold_expiry_interval_seconds,
            booking_service.expire_holds,
        ),
        PeriodicJob(
            "booking.mark_no_shows",  # DECISIONS D75
            settings.schedule_interval_seconds,
            booking_service.mark_no_shows,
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
        PeriodicJob(
            "payment.collect_penalties",
            settings.penalty_interval_seconds,
            partial(payment_service.collect_penalties, provider=provider),
        ),
        PeriodicJob(
            "notification.send",
            settings.notification_interval_seconds,
            partial(notification_service.send_due, channels=channels),
        ),
        PeriodicJob(
            "notification.starting_soon",
            settings.schedule_interval_seconds,
            notification_service.starting_soon,
        ),
        PeriodicJob(
            "notification.overstays",
            settings.schedule_interval_seconds,
            notification_service.overstays,
        ),
        PeriodicJob(
            "notification.weekly_digest",
            settings.schedule_interval_seconds,
            notification_service.weekly_digest,
            period=WEEKLY_DIGEST,
        ),
        PeriodicJob(
            WEEKLY_PAYOUTS_JOB,
            settings.schedule_interval_seconds,
            _payouts(payouts),
            period=WEEKLY_PAYOUTS,
        ),
        PeriodicJob(
            "earnings.send_payouts",
            settings.schedule_interval_seconds,
            _send_payouts(payouts),
        ),
        PeriodicJob(
            "risk.purge_signals",
            settings.idempotency_purge_interval_seconds,
            risk_service.purge_signals,
        ),
        PeriodicJob(
            "idempotency.purge_expired",
            settings.idempotency_purge_interval_seconds,
            idempotency.purge_expired,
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
    metrics_server = _serve_metrics(settings)
    log.info("worker.started", env=settings.env, poll_seconds=settings.worker_poll_seconds)
    next_sample = 0.0
    try:
        while not stop.is_set():
            if time.monotonic() >= next_sample:
                next_sample = time.monotonic() + SAMPLE_SECONDS
                _sample(session_factory, redis_client)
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
        if metrics_server is not None:
            metrics_server.shutdown()
            metrics_server.server_close()
        engine.dispose()
        if redis_client is not None:
            redis_client.close()
        log.info("worker.stopped")


def _serve_metrics(settings: Settings) -> WSGIServer | None:
    """The worker's /metrics, under the API's rule (no token in production: not served). A
    taken port is logged, and the worker runs on without metrics."""
    if settings.worker_metrics_port == 0:
        return None
    if settings.is_production and not settings.metrics_token:
        log.warning("worker.metrics_not_served", reason="METRICS_TOKEN is not set")
        return None
    try:
        server = start_metrics_server(
            settings.worker_metrics_host, settings.worker_metrics_port, settings.metrics_token
        )
    except OSError as exc:  # the port is taken: the outbox and jobs matter more than metrics
        log.error(
            "worker.metrics_unavailable",
            host=settings.worker_metrics_host,
            port=settings.worker_metrics_port,
            error=type(exc).__name__,
        )
        return None
    log.info(
        "worker.metrics_serving",
        host=settings.worker_metrics_host,
        port=settings.worker_metrics_port,
    )
    return server


def _sample(session_factory: sessionmaker[Session], redis_client: Redis | None) -> None:
    """The outbox lag gauges, and a Redis PING for its availability gauge."""
    redis_status(redis_client)  # never raises; the timed client records the outcome
    try:
        with session_factory() as session:
            measure_lag(session)
    except Exception:  # a gauge is not worth stopping for
        log.exception("worker.lag_sample_failed")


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
