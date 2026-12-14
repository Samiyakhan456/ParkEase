"""FastAPI application factory.

Routes: operational endpoints (/healthz, /readyz, /metrics), the API under /api/v1 (filled
gate by gate), Swagger UI at /docs, and the static frontend at / (spec section 15.1).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.core import health
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import Settings, get_settings
from app.core.crypto import FieldCipher
from app.core.db import make_engine, make_session_factory
from app.core.errors import register_error_handlers
from app.core.idempotency import IdempotencyCache
from app.core.locks import Locks
from app.core.logging import configure_logging, get_logger
from app.core.messaging import make_messenger
from app.core.public_config import router as public_config_router
from app.core.rate_limit import RateLimiter
from app.core.redis import RedisGuard, make_redis
from app.core.request_context import RequestContextMiddleware
from app.core.security_headers import SecurityHeadersMiddleware
from app.core.storage import LocalStorage
from app.modules.access.gate_controller import NoopGateController
from app.modules.access.qr_state import QrStateCache
from app.modules.access.router import router as access_router
from app.modules.admin.router import router as admin_router
from app.modules.availability.router import router as availability_router
from app.modules.booking.router import router as booking_router
from app.modules.dispute.router import router as dispute_router
from app.modules.earnings.providers import make_payout_provider
from app.modules.earnings.router import router as earnings_router
from app.modules.geo.cache import GeoCache
from app.modules.geo.geocoding import make_geocoder
from app.modules.geo.hot_zones import HotZones
from app.modules.geo.router import router as geo_router
from app.modules.host.router import router as host_router
from app.modules.identity import service as identity_service
from app.modules.identity.router import router as identity_router
from app.modules.listing.router import router as listing_router
from app.modules.notification.router import router as notification_router
from app.modules.payment.dev_router import router as mock_gateway_router
from app.modules.payment.providers import make_payment_provider
from app.modules.payment.providers.mock import HttpWebhookSender
from app.modules.payment.router import router as payment_router
from app.modules.review.router import router as review_router
from app.modules.risk.router import router as risk_router

log = get_logger("app.main")

# JSON bodies are small; upload routes set their own, larger limit.
MAX_JSON_BODY_BYTES = 1024 * 1024


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    engine = make_engine(settings.database_url)
    redis_client = make_redis(settings.redis_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # The /media mount needs its directory to exist (a fresh volume may not have it yet).
        for directory in (settings.storage_dir, settings.private_storage_dir):
            directory.mkdir(parents=True, exist_ok=True)
        log.info("api.started", env=settings.env, version=__version__)
        if settings.is_production and settings.mock_gateway_enabled:
            log.warning("api.demo_payments_on", provider=settings.payment_provider)
        yield
        engine.dispose()
        if redis_client is not None:
            redis_client.close()
        log.info("api.stopped")

    app = FastAPI(
        title="ParkEase API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.redis = redis_client
    # The spec 13 keys added in Gate 8b share one guard: after a Redis failure they all take
    # their database path for 30 seconds instead of waiting on a dead connection each time.
    redis_guard = RedisGuard(redis_client, name="api")
    app.state.locks = Locks(redis_guard)
    app.state.idempotency_cache = IdempotencyCache(redis_guard)
    app.state.qr_state = QrStateCache(redis_guard)
    app.state.hot_zones = HotZones(redis_guard, window_seconds=settings.hot_zone_window_seconds)
    app.state.rate_limiter = RateLimiter(redis_client, key_secret=settings.jwt_secret)
    app.state.messenger = make_messenger(settings)
    app.state.field_cipher = FieldCipher.from_settings(settings)
    app.state.public_storage = LocalStorage(settings.storage_dir)
    app.state.private_storage = LocalStorage(settings.private_storage_dir)
    app.state.geo_cache = GeoCache(
        redis_client, nearby_ttl_seconds=settings.nearby_cache_ttl_seconds
    )
    app.state.geocoder = make_geocoder(settings)
    app.state.payment_provider = make_payment_provider(settings)
    app.state.payout_provider = make_payout_provider(settings)
    # The mock gateway posts its webhooks to the API over HTTP, as a provider would.
    app.state.webhook_sender = HttpWebhookSender(settings.internal_api_url)
    # Automated barriers are future work (spec 8.8): the controller does nothing.
    app.state.gate_controller = NoopGateController()
    # Identity decides who a bearer token belongs to (core/deps.py calls this on each request).
    app.state.principal_loader = identity_service.load_principal

    register_error_handlers(app)
    # Added last = outermost: security headers wrap everything, including the
    # INTERNAL_ERROR responses written by the request-context middleware.
    app.add_middleware(BodyLimitMiddleware, default_bytes=MAX_JSON_BODY_BYTES, openapi=app.openapi)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)

    app.include_router(health.router)
    api = APIRouter(prefix="/api/v1")
    api.include_router(identity_router, tags=["identity"])
    api.include_router(host_router, tags=["hosts"])
    api.include_router(listing_router, tags=["listings"])
    api.include_router(geo_router, tags=["search"])
    api.include_router(availability_router, tags=["availability"])
    api.include_router(booking_router, tags=["bookings"])
    api.include_router(payment_router, tags=["payments"])
    api.include_router(access_router, tags=["access"])
    api.include_router(notification_router, tags=["notifications"])
    api.include_router(review_router, tags=["reviews"])
    api.include_router(dispute_router, tags=["disputes"])
    api.include_router(earnings_router, tags=["earnings"])
    api.include_router(risk_router, tags=["risk"])
    api.include_router(admin_router, tags=["admin"])
    if settings.mock_gateway_enabled:  # development, tests, or DEMO_PAYMENTS (D91)
        api.include_router(mock_gateway_router, tags=["development"])
    api.include_router(public_config_router)
    app.include_router(api)

    # Listing photos (public, random names). Verification documents live in a different
    # directory that is never mounted (HOST-R2).
    app.mount("/media", StaticFiles(directory=settings.storage_dir, check_dir=False), name="media")

    # Last, so API and operational routes match first.
    if settings.frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True), name="frontend")

    return app


app = create_app()
