"""Operational endpoints (spec section 14.3): liveness, readiness and Prometheus metrics."""

import hmac
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.core.config import Settings
from app.core.db import database_is_ready
from app.core.errors import AppError
from app.core.redis import redis_status

router = APIRouter(tags=["operations"])


@router.get("/healthz", summary="Liveness: the process is up")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", summary="Readiness: the database is required, Redis is optional")
def readyz(request: Request) -> JSONResponse:
    database = "ok" if database_is_ready(request.app.state.engine) else "down"
    cache = redis_status(request.app.state.redis)
    if database == "down":
        status, http_status = "down", 503
    elif cache != "ok":
        status, http_status = "degraded", 200
    else:
        status, http_status = "ok", 200
    body: dict[str, Any] = {"status": status, "checks": {"database": database, "redis": cache}}
    return JSONResponse(body, status_code=http_status)


@router.get("/metrics", include_in_schema=False)
def metrics(request: Request) -> Response:
    settings: Settings = request.app.state.settings
    if settings.metrics_token:
        supplied = request.headers.get("Authorization", "")
        expected = f"Bearer {settings.metrics_token}"
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise AppError("UNAUTHENTICATED", "A metrics token is required.", 401)
    elif settings.is_production:
        raise AppError("NOT_FOUND", "Not found.", 404)
    redis_status(request.app.state.redis)  # keeps parkease_redis_up current at every scrape
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
