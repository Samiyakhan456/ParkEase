"""Administration routes (spec 8.15): audit logs, configuration and the metrics summary."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.core.clock import UtcDatetime
from app.core.deps import AdminDep, MetaDep, SessionDep
from app.modules.admin import service
from app.modules.admin.schemas import AuditLogPage, ConfigUpdate, ConfigView, MetricsSummary

router = APIRouter()


@router.get(
    "/admin/audit-logs",
    response_model=AuditLogPage,
    summary="Audit log, newest first (ADMIN-F11)",
)
def audit_logs(
    _: AdminDep,
    session: SessionDep,
    action: Annotated[
        str | None,
        Query(max_length=100, description="An action, or a prefix ending in '.' (payout.)"),
    ] = None,
    entity_type: Annotated[str | None, Query(max_length=100)] = None,
    entity_id: Annotated[str | None, Query(max_length=100)] = None,
    actor_id: uuid.UUID | None = None,
    start: Annotated[UtcDatetime | None, Query(alias="from")] = None,
    end: Annotated[UtcDatetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> AuditLogPage:
    return service.list_audit_logs(
        session,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_id=actor_id,
        start=start,
        end=end,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/admin/config",
    response_model=ConfigView,
    summary="Platform configuration: every key, its value in force and its default (ADMIN-F10)",
)
def get_config(_: AdminDep, session: SessionDep) -> ConfigView:
    return service.get_config(session)


@router.put(
    "/admin/config",
    response_model=ConfigView,
    summary="Change configuration keys (ADMIN-F10, audited)",
    responses={422: {"description": "Unknown key or invalid value"}},
)
def put_config(
    data: ConfigUpdate, admin: AdminDep, session: SessionDep, meta: MetaDep
) -> ConfigView:
    return service.update_config(session, admin, data.values, meta)


@router.get(
    "/admin/metrics/summary",
    response_model=MetricsSummary,
    response_model_by_alias=True,
    summary="MVP success metrics for a period, by default the last 30 days (spec 20.3)",
)
def metrics_summary(
    _: AdminDep,
    session: SessionDep,
    start: Annotated[UtcDatetime | None, Query(alias="from")] = None,
    end: Annotated[UtcDatetime | None, Query(alias="to", description="Exclusive")] = None,
) -> MetricsSummary:
    return service.metrics_summary(session, start, end)
