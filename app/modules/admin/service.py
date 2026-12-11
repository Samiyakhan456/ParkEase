"""Administration (spec 8.15): audit-log access (ADMIN-F11), platform configuration
(ADMIN-F10, every change audited) and the metrics summary (spec 20.3).

The other admin screens' data stays with the module that owns it (`/admin/bookings` in
Booking, `/admin/payments` in Payment, ...); this module owns no table. The audit log and
`platform_config` are shared core tables, and the metrics come from each module's counts.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import analytics, audit, clock
from app.core.audit import AuditLog, RequestMeta
from app.core.auth import Capability, Principal
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.platform_config import DEFAULTS, PlatformConfigEntry, Policies
from app.modules.access import service as access_service
from app.modules.admin import metrics
from app.modules.admin.schemas import (
    AuditLogEntry,
    AuditLogPage,
    ConfigItem,
    ConfigView,
    MetricsSummary,
)
from app.modules.booking import service as booking_service
from app.modules.dispute import service as dispute_service
from app.modules.geo import service as geo_service
from app.modules.host import service as host_service
from app.modules.listing import service as listing_service
from app.modules.payment import service as payment_service
from app.modules.risk import service as risk_service

log = get_logger("app.admin")

MAX_METRICS_DAYS = 366


# ---------- audit logs (ADMIN-F11) ----------


def list_audit_logs(
    session: Session,
    *,
    action: str | None,
    entity_type: str | None,
    entity_id: str | None,
    actor_id: uuid.UUID | None,
    start: datetime | None,
    end: datetime | None,
    limit: int,
    offset: int,
) -> AuditLogPage:
    """Newest first. `action` matches a whole action or, ending in '.', every action that
    starts with it (e.g. `payout.`)."""
    conditions: list[ColumnElement[bool]] = []
    if action is not None:
        if action.endswith("."):
            escaped = action.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append(AuditLog.action.like(escaped + "%"))
        else:
            conditions.append(AuditLog.action == action)
    if entity_type is not None:
        conditions.append(AuditLog.entity_type == entity_type)
    if entity_id is not None:
        conditions.append(AuditLog.entity_id == entity_id)
    if actor_id is not None:
        conditions.append(AuditLog.actor_id == actor_id)
    if start is not None:
        conditions.append(AuditLog.created_at >= start)
    if end is not None:
        conditions.append(AuditLog.created_at < end)
    total = session.scalar(select(func.count()).select_from(AuditLog).where(*conditions)) or 0
    rows = session.execute(
        select(AuditLog)
        .where(*conditions)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(limit)
        .offset(offset)
    ).scalars()
    return AuditLogPage(
        items=[
            AuditLogEntry(
                id=row.id,
                actor_id=row.actor_id,
                actor_role=row.actor_role,
                action=row.action,
                entity_type=row.entity_type,
                entity_id=row.entity_id,
                before=row.before,
                after=row.after,
                request_id=row.request_id,
                ip=None if row.ip is None else str(row.ip),
                created_at=row.created_at,
            )
            for row in rows
        ],
        limit=limit,
        offset=offset,
        total=total,
    )


# ---------- platform configuration (ADMIN-F10, spec 7.3) ----------


def _json(value: Any) -> Any:
    return value.model_dump(mode="json") if isinstance(value, BaseModel) else value


def get_config(session: Session) -> ConfigView:
    """Every key of spec 7.3: the value in force, its default, and who last set it.

    A stored value that no longer validates is shown with the default in force (it is
    ignored the same way when policies are loaded)."""
    rows = {
        row.key: row
        for row in session.execute(
            select(PlatformConfigEntry)
            .where(PlatformConfigEntry.key.in_(Policies.model_fields))
            # Sessions keep objects after commit (expire_on_commit=False): read the rows anew,
            # or the answer to an update would show values from before it.
            .execution_options(populate_existing=True)
        ).scalars()
    }
    items = []
    for key in Policies.model_fields:
        default = _json(getattr(DEFAULTS, key))
        row = rows.get(key)
        value = default
        if row is not None:
            try:
                value = _json(getattr(Policies.model_validate({key: row.value}), key))
            except ValidationError:
                value = default
        items.append(
            ConfigItem(
                key=key,
                value=value,
                default=default,
                stored=row is not None,
                updated_by=None if row is None else row.updated_by,
                updated_at=None if row is None else row.updated_at,
            )
        )
    return ConfigView(items=items)


def _validated(values: dict[str, Any]) -> dict[str, Any]:
    """Each new value checked on its own (null: back to the default). Nested settings are
    replaced whole, with their missing fields filled from the defaults."""
    unknown = sorted(set(values) - set(Policies.model_fields))
    if unknown:
        raise AppError("VALIDATION_ERROR", "Unknown configuration keys.", 422, {"keys": unknown})
    clean: dict[str, Any] = {}
    problems: list[dict[str, Any]] = []
    for key, value in values.items():
        if value is None:
            clean[key] = None
            continue
        try:
            clean[key] = _json(getattr(Policies.model_validate({key: value}), key))
        except ValidationError as error:
            problems.extend(
                {"field": ".".join(str(part) for part in issue["loc"]), "issue": issue["msg"]}
                for issue in error.errors(include_url=False, include_input=False)
            )
    if problems:
        raise AppError("VALIDATION_ERROR", "Some values are not valid.", 422, {"fields": problems})
    return clean


def update_config(
    session: Session, principal: Principal, values: dict[str, Any], meta: RequestMeta
) -> ConfigView:
    """ADMIN-F10: set (or reset, with null) some keys. One audit row per key that changes,
    with the value before and after; the change applies to the next business operation,
    since policies are read per operation and not cached (bookings keep their snapshot)."""
    clean = _validated(values)
    if clean:
        current = {
            row.key: row
            for row in session.execute(
                select(PlatformConfigEntry)
                .where(PlatformConfigEntry.key.in_(clean))
                .with_for_update()
            ).scalars()
        }
        for key, value in clean.items():
            row = current.get(key)
            before = None if row is None else row.value
            if value == before or (value is None and row is None):
                continue
            if value is None:
                session.delete(row)
            else:
                session.execute(
                    pg_insert(PlatformConfigEntry)
                    .values(
                        key=key, value=value, updated_by=principal.user_id, updated_at=clock.now()
                    )
                    .on_conflict_do_update(
                        index_elements=[PlatformConfigEntry.key],
                        set_={
                            "value": value,
                            "updated_by": principal.user_id,
                            "updated_at": clock.now(),
                        },
                    )
                )
            audit.record(
                session,
                action="config.update",
                entity_type="platform_config",
                entity_id=key,
                actor_id=principal.user_id,
                actor_role=principal.role_for(Capability.ADMINISTER),
                meta=meta,
                before={"value": before, "stored": row is not None},
                after={"value": value, "stored": value is not None},
            )
            log.info("admin.config_updated", key=key, reset=value is None)
        session.commit()
    return get_config(session)


# ---------- metrics summary (spec 20.3) ----------


def _period(start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    end = end or clock.now()
    start = start or end - timedelta(days=30)
    if start >= end or end - start > timedelta(days=MAX_METRICS_DAYS):
        raise AppError(
            "VALIDATION_ERROR",
            f"'from' must be before 'to', at most {MAX_METRICS_DAYS} days apart.",
            422,
        )
    return start, end


def _search_to_booking(session: Session, start: datetime, end: datetime) -> list[float]:
    """For each search session that made a booking in the period: seconds from the session's
    first search to its first booking."""
    booked = analytics.first_by_session(session, analytics.BOOKING_CREATED, start, end)
    searched = geo_service.first_searches(session, booked)
    return [
        (booked_at - searched[session_id]).total_seconds()
        for session_id, booked_at in booked.items()
        if session_id in searched and searched[session_id] <= booked_at
    ]


def metrics_summary(
    session: Session, start: datetime | None, end: datetime | None
) -> MetricsSummary:
    start, end = _period(start, end)
    counts = metrics.Counts(
        start=start,
        end=end,
        supply=listing_service.supply_counts(session, start, end),
        verified_hosts=host_service.count_verified(session),
        searches=geo_service.count_searches(session, start, end),
        demand=booking_service.demand_counts(session, start, end),
        booking_conflicts=analytics.count(session, analytics.BOOKING_CONFLICT, start, end),
        search_to_booking_seconds=_search_to_booking(session, start, end),
        revenue=payment_service.revenue_counts(session, start, end),
        scans=access_service.scan_counts(session, start, end),
        disputes=dispute_service.count_between(session, start, end),
        risk_flags=risk_service.flags_between(session, start, end),
    )
    return metrics.summarize(counts)
