"""Risk service (spec 8.14): the only code that writes `risk_flags` and `risk_signals`.

The handlers (handlers.py) call `observe_*` from outbox events (RISK-F1). Each first records
a signal per subject for the event; a signal already recorded means the event was seen, so
nothing is counted twice. Each rule then counts the subject's signals in its window and, on a
hit, raises a flag: one OPEN flag per rule and subject, which later hits add to (RISK-F2,
RISK-R2). A rule's window starts no earlier than the last review of that rule's flag for the
subject, so what an admin dismissed is not flagged again from the same events. Rules never
suspend anyone (RISK-R1); an admin may, from the review queue (RISK-F3, F4; audited).
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import audit, clock
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal
from app.core.crypto import FieldCipher
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.metrics import RISK_FLAGS
from app.core.platform_config import RiskRules, load_policies
from app.modules.booking import service as booking_service
from app.modules.host import service as host_service
from app.modules.identity import service as identity_service
from app.modules.listing import service as listing_service
from app.modules.risk import rules
from app.modules.risk.models import OPEN_CONDITION, RiskFlag, RiskSignal
from app.modules.risk.rules import Hit, Window
from app.modules.risk.schemas import FlagStatus, ReviewRequest, RiskFlagPage, RiskFlagResponse

log = get_logger(__name__)

SIGNAL_RETENTION = timedelta(days=2)  # longer than any rule's window
REVIEWED_STATUS = {"dismiss": "DISMISSED", "confirm": "REVIEWED", "suspend_subject": "ACTIONED"}


# ---------- signals and flags ----------


def _signal(
    session: Session,
    event_id: int,
    signal: str,
    subject_type: str,
    subject_id: uuid.UUID,
    details: dict[str, Any] | None = None,
) -> bool:
    """Record what the event says about the subject; False if this event was already seen."""
    inserted = session.scalar(
        pg_insert(RiskSignal)
        .values(
            event_id=event_id,
            signal=signal,
            subject_type=subject_type,
            subject_id=subject_id,
            details=details or {},
            occurred_at=clock.now(),
        )
        .on_conflict_do_nothing(index_elements=["event_id", "signal", "subject_type", "subject_id"])
        .returning(RiskSignal.id)
    )
    return inserted is not None


def _since(
    session: Session, rule: str, subject_type: str, subject_id: uuid.UUID, window: timedelta
) -> datetime:
    """Where a rule's window starts: `window` ago, or the last review of its flag."""
    start = clock.now() - window
    reviewed = session.scalar(
        select(func.max(RiskFlag.reviewed_at)).where(
            RiskFlag.rule_code == rule,
            RiskFlag.subject_type == subject_type,
            RiskFlag.subject_id == subject_id,
        )
    )
    return max(start, reviewed) if reviewed is not None else start


def _signals(
    session: Session, signal: str, subject_type: str, subject_id: uuid.UUID, since: datetime
) -> list[RiskSignal]:
    return list(
        session.execute(
            select(RiskSignal)
            .where(
                RiskSignal.signal == signal,
                RiskSignal.subject_type == subject_type,
                RiskSignal.subject_id == subject_id,
                RiskSignal.occurred_at > since,
            )
            .order_by(RiskSignal.occurred_at, RiskSignal.id)
        ).scalars()
    )


def _count(
    session: Session, signal: str, subject_type: str, subject_id: uuid.UUID, since: datetime
) -> int:
    return int(
        session.scalar(
            select(func.count()).where(
                RiskSignal.signal == signal,
                RiskSignal.subject_type == subject_type,
                RiskSignal.subject_id == subject_id,
                RiskSignal.occurred_at > since,
            )
        )
        or 0
    )


def _flag(
    session: Session, rule: str, subject_type: str, subject_id: uuid.UUID, hit: Hit | None
) -> None:
    """Raise the rule's flag on the subject, or add a hit to the open one (RISK-R2)."""
    if hit is None:
        return
    now = clock.now()
    statement = pg_insert(RiskFlag).values(
        id=uuid.uuid4(),
        subject_type=subject_type,
        subject_id=subject_id,
        rule_code=rule,
        score=hit.score,
        details=hit.details,
        status="OPEN",
        source="RULE",
        hits=1,
        created_at=now,
        updated_at=now,
    )
    session.execute(
        statement.on_conflict_do_update(
            index_elements=["rule_code", "subject_type", "subject_id"],
            index_where=text(OPEN_CONDITION),  # literal: see the model
            set_={
                "hits": RiskFlag.hits + 1,
                "score": func.greatest(RiskFlag.score, statement.excluded.score),
                "details": statement.excluded.details,
                "updated_at": now,
            },
        )
    )
    RISK_FLAGS.labels(rule).inc()
    log.warning("risk.flagged", rule=rule, subject_type=subject_type, subject_id=str(subject_id))


def _rules(session: Session) -> RiskRules:
    return load_policies(session).risk_rules


def _minutes(value: int) -> timedelta:
    return timedelta(minutes=value)


# ---------- observing events (RISK-F1) ----------


def observe_booking_created(
    session: Session,
    event_id: int,
    user_id: uuid.UUID,
    listing_id: uuid.UUID,
    window: Window,
) -> None:
    """RISK_DUPLICATE_BOOKING and the "many bookings" half of RISK_SUSPICIOUS_BOOKING_PATTERN."""
    details = {
        "listing_id": str(listing_id),
        "start": window.start.isoformat(),
        "end": window.end.isoformat(),
    }
    if not _signal(session, event_id, "booking_created", "user", user_id, details):
        return
    thresholds = _rules(session)
    since = _since(
        session,
        rules.DUPLICATE_BOOKING,
        "user",
        user_id,
        _minutes(thresholds.duplicate_booking_minutes),
    )
    earlier = [
        Window(
            datetime.fromisoformat(signal.details["start"]),
            datetime.fromisoformat(signal.details["end"]),
        )
        for signal in _signals(session, "booking_created", "user", user_id, since)
        if signal.event_id != event_id and signal.details.get("listing_id") == str(listing_id)
    ]
    hit = rules.duplicate_booking(window, earlier, thresholds)
    if hit is not None:
        hit = Hit(hit.score, {**hit.details, "listing_id": str(listing_id)})
    _flag(session, rules.DUPLICATE_BOOKING, "user", user_id, hit)
    _check_booking_pattern(session, user_id, thresholds)


def _check_booking_pattern(session: Session, user_id: uuid.UUID, thresholds: RiskRules) -> None:
    rule = rules.SUSPICIOUS_BOOKING_PATTERN
    made = _count(
        session,
        "booking_created",
        "user",
        user_id,
        _since(session, rule, "user", user_id, timedelta(hours=1)),
    )
    window = timedelta(hours=thresholds.short_cancellation_hours)
    short = _count(
        session,
        "short_booking_cancelled",
        "user",
        user_id,
        _since(session, rule, "user", user_id, window),
    )
    _flag(session, rule, "user", user_id, rules.suspicious_booking_pattern(made, short, thresholds))


def observe_booking_cancelled(
    session: Session, event_id: int, booking_id: uuid.UUID, user_id: uuid.UUID, by: str | None
) -> None:
    """RISK_CANCELLATION_PATTERN and the "short bookings cancelled" half of
    RISK_SUSPICIOUS_BOOKING_PATTERN. Only the driver's own cancellations count."""
    if by != "driver":
        return
    thresholds = _rules(session)
    booking = booking_service.notice_bookings(session, [booking_id]).get(booking_id)
    short = booking is not None and booking.end_time - booking.start_time <= _minutes(
        thresholds.short_booking_minutes
    )
    signal = "short_booking_cancelled" if short else "booking_cancelled"
    if not _signal(session, event_id, signal, "user", user_id, {"booking_id": str(booking_id)}):
        return
    if short:
        _check_booking_pattern(session, user_id, thresholds)
    statuses = booking_service.recent_statuses(session, user_id, thresholds.cancellation_sample)
    _flag(
        session,
        rules.CANCELLATION_PATTERN,
        "user",
        user_id,
        rules.cancellation_pattern(statuses, thresholds),
    )


def observe_payment_failed(
    session: Session, event_id: int, user_id: uuid.UUID, payment_id: uuid.UUID
) -> None:
    """RISK_PAYMENT_FAILURES."""
    if not _signal(
        session, event_id, "payment_failed", "user", user_id, {"payment_id": str(payment_id)}
    ):
        return
    thresholds = _rules(session)
    rule = rules.PAYMENT_FAILURES
    since = _since(session, rule, "user", user_id, _minutes(thresholds.payment_failure_minutes))
    failed = _count(session, "payment_failed", "user", user_id, since)
    _flag(session, rule, "user", user_id, rules.payment_failures(failed, thresholds))


def observe_scan_denied(
    session: Session,
    event_id: int,
    reason: str,
    booking_id: uuid.UUID | None,
    scanner_id: uuid.UUID | None,
    listing_id: uuid.UUID | None,
) -> None:
    """RISK_FAILED_QR_SCANS (per booking's pass and per scanner) and RISK_QR_REPLAY."""
    thresholds = _rules(session)
    window = _minutes(thresholds.failed_scans_minutes)
    details = {"reason": reason, "listing_id": str(listing_id) if listing_id else None}
    subjects = [("booking", booking_id), ("scanner", scanner_id)]
    for subject_type, subject_id in subjects:
        if subject_id is None:
            continue
        if not _signal(session, event_id, "scan_denied", subject_type, subject_id, details):
            return  # seen already
        rule = rules.FAILED_QR_SCANS
        since = _since(session, rule, subject_type, subject_id, window)
        failed = _count(session, "scan_denied", subject_type, subject_id, since)
        hit = rules.failed_qr_scans(failed, thresholds)
        _flag(session, rule, subject_type, subject_id, hit)
    if booking_id is None:
        return
    booking = booking_service.notice_bookings(session, [booking_id]).get(booking_id)
    hit = rules.qr_replay(reason, booking.status if booking is not None else None)
    if hit is not None and booking is not None:
        hit = Hit(hit.score, {**hit.details, "user_id": str(booking.user_id), **details})
    _flag(session, rules.QR_REPLAY, "booking", booking_id, hit)


def observe_listing(
    session: Session,
    event_id: int,
    host_id: uuid.UUID,
    listing_id: uuid.UUID,
    *,
    created: bool = False,
    rejected: bool = False,
) -> None:
    """RISK_HOST_LISTING_ABUSE, on a listing created, changed or rejected."""
    signal = "listing_created" if created else "listing_rejected" if rejected else "listing_changed"
    if not _signal(session, event_id, signal, "host", host_id, {"listing_id": str(listing_id)}):
        return
    thresholds = _rules(session)
    rule = rules.HOST_LISTING_ABUSE
    made = _count(
        session,
        "listing_created",
        "host",
        host_id,
        _since(session, rule, "host", host_id, timedelta(hours=24)),
    )
    similar = [
        (str(found.listing_id), str(found.host_id), found.why)
        for found in listing_service.similar_listings_of_other_hosts(
            session, listing_id, thresholds.duplicate_listing_metres
        )
    ]
    refused = listing_service.count_rejected(session, host_id)
    hit = rules.host_listing_abuse(made, similar, refused, thresholds)
    if hit is not None:
        hit = Hit(hit.score, {**hit.details, "listing_id": str(listing_id)})
    _flag(session, rule, "host", host_id, hit)


def observe_refresh_token_reuse(session: Session, event_id: int, user_id: uuid.UUID) -> None:
    if _signal(session, event_id, "refresh_token_reused", "user", user_id):
        _flag(session, rules.REFRESH_TOKEN_REUSE, "user", user_id, rules.refresh_token_reuse())


def purge_signals(session: Session, *, batch: int = 5000) -> int:
    """The worker deletes signals older than any rule's window."""
    old = (
        select(RiskSignal.id)
        .where(RiskSignal.occurred_at < clock.now() - SIGNAL_RETENTION)
        .limit(batch)
        .scalar_subquery()
    )
    result = session.execute(delete(RiskSignal).where(RiskSignal.id.in_(old)))
    return int(getattr(result, "rowcount", 0) or 0)


def count_open(session: Session) -> int:
    """Open flags (spec 20.3 metrics summary)."""
    return int(
        session.scalar(select(func.count()).select_from(RiskFlag).where(RiskFlag.status == "OPEN"))
        or 0
    )


# ---------- the admin queue (RISK-F3, F4) ----------


def _response(flag: RiskFlag) -> RiskFlagResponse:
    return RiskFlagResponse.model_validate(flag, from_attributes=True)


def list_flags(
    session: Session, status: FlagStatus | None, rule: str | None, limit: int, offset: int
) -> RiskFlagPage:
    """Highest score first, then oldest."""
    conditions: list[ColumnElement[bool]] = []
    if status is not None:
        conditions.append(RiskFlag.status == status)
    if rule is not None:
        conditions.append(RiskFlag.rule_code == rule)
    total = session.scalar(select(func.count()).select_from(RiskFlag).where(*conditions)) or 0
    flags = session.execute(
        select(RiskFlag)
        .where(*conditions)
        .order_by(RiskFlag.score.desc(), RiskFlag.created_at, RiskFlag.id)
        .limit(limit)
        .offset(offset)
    ).scalars()
    return RiskFlagPage(
        items=[_response(flag) for flag in flags], limit=limit, offset=offset, total=total
    )


def _suspend(
    session: Session,
    principal: Principal,
    flag: RiskFlag,
    cipher: FieldCipher,
    reason: str,
    meta: RequestMeta,
) -> dict[str, str]:
    """Suspend the account behind the flag (the other module audits and commits it, with the
    flag's own changes, in one transaction)."""
    if flag.subject_type == "host":
        host_service.suspend_host(session, principal, flag.subject_id, reason, cipher, meta)
        return {"suspended": "host", "host_id": str(flag.subject_id)}
    user_id = flag.subject_id
    if flag.subject_type == "booking":
        booking = booking_service.notice_bookings(session, [flag.subject_id]).get(flag.subject_id)
        if booking is None:  # pragma: no cover - bookings are never deleted
            raise AppError("NOT_FOUND", "The flagged booking no longer exists.", 404)
        user_id = booking.user_id
    elif flag.subject_type != "user":
        raise AppError(
            "INVALID_TRANSITION",
            "A scanner is not an account: revoke its key from the listing's gates instead.",
            409,
            {"subject_type": flag.subject_type},
        )
    identity_service.suspend_user(session, principal, user_id, reason, meta)
    return {"suspended": "user", "user_id": str(user_id)}


def review(
    session: Session,
    principal: Principal,
    flag_id: uuid.UUID,
    data: ReviewRequest,
    cipher: FieldCipher,
    meta: RequestMeta,
) -> RiskFlagResponse:
    """dismiss, confirm or suspend_subject (RISK-F3, F4), audited."""
    flag = session.get(RiskFlag, flag_id, with_for_update=True, populate_existing=True)
    if flag is None:
        raise AppError("NOT_FOUND", "No such risk flag.", 404)
    if flag.status != "OPEN":
        raise AppError(
            "INVALID_TRANSITION",
            f"This flag was already reviewed ({flag.status}).",
            409,
            {"status": flag.status},
        )
    now = clock.now()
    flag.status = REVIEWED_STATUS[data.action]
    flag.reviewed_by = principal.user_id
    flag.review_note = data.note
    flag.reviewed_at = now
    flag.updated_at = now
    audit.record(
        session,
        action=f"risk.{data.action}",
        entity_type="risk_flag",
        entity_id=flag.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.ADMINISTER),
        meta=meta,
        before={"status": "OPEN"},
        after={"status": flag.status, "note": data.note},
    )
    session.flush()
    response = _response(flag)
    if data.action == "suspend_subject":
        reason = f"Risk review ({flag.rule_code}): {data.note}"
        _suspend(session, principal, flag, cipher, reason, meta)  # commits
    else:
        session.commit()
    log.info("risk.reviewed", flag_id=str(flag_id), action=data.action)
    return response


def flags_between(session: Session, start: datetime, end: datetime) -> dict[str, int]:
    """Flags raised in [start, end) by rule (spec 20.3 fraud attempts)."""
    rows = session.execute(
        select(RiskFlag.rule_code, func.count())
        .where(RiskFlag.created_at >= start, RiskFlag.created_at < end)
        .group_by(RiskFlag.rule_code)
        .order_by(RiskFlag.rule_code)
    ).all()
    return {str(rule): int(count) for rule, count in rows}
