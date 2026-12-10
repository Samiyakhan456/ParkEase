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
from app.core.config import Settings, get_settings
from app.core.db import make_engine, make_session_factory
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging, get_logger
from app.core.redis import make_redis
from app.core.request_context import RequestContextMiddleware
from app.core.security_headers import SecurityHeadersMiddleware

log = get_logger("app.main")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    engine = make_engine(settings.database_url)
    redis_client = make_redis(settings.redis_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        log.info("api.started", env=settings.env, version=__version__)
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

    register_error_handlers(app)
    # Added last = outermost: security headers wrap everything, including the
    # INTERNAL_ERROR responses written by the request-context middleware.
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)

    app.include_router(health.router)
    api = APIRouter(prefix="/api/v1")
    # Domain routers are included here from Gate 1 onward.
    app.include_router(api)

    # Last, so API and operational routes match first.
    if settings.frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True), name="frontend")

    return app


app = create_app()
