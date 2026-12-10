"""Audit-log infrastructure (spec 6.4, ADMIN-R1) and the append-only rule (spec 7.2)."""

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core import audit
from app.core.audit import AuditLog, RequestMeta


def _write_row(session_factory: sessionmaker[Session]) -> int:
    with session_factory() as session:
        audit.record(
            session,
            action="user.suspended",
            entity_type="user",
            entity_id=uuid.UUID(int=7),
            actor_id=uuid.UUID(int=1),
            actor_role="ADMIN",
            meta=RequestMeta(request_id="req-123", ip="203.0.113.9"),
            before={"status": "ACTIVE"},
            after={"status": "SUSPENDED"},
        )
        session.commit()
        return session.execute(select(AuditLog.id)).scalar_one()


def test_audit_row_records_actor_entity_change_request_and_ip(
    session_factory: sessionmaker[Session],
) -> None:
    row_id = _write_row(session_factory)
    with session_factory() as session:
        row = session.get(AuditLog, row_id)
        assert row is not None
        assert (row.actor_id, row.actor_role) == (uuid.UUID(int=1), "ADMIN")
        assert (row.action, row.entity_type, row.entity_id) == (
            "user.suspended",
            "user",
            str(uuid.UUID(int=7)),
        )
        assert (row.before, row.after) == ({"status": "ACTIVE"}, {"status": "SUSPENDED"})
        assert (row.request_id, str(row.ip)) == ("req-123", "203.0.113.9")
        assert row.created_at is not None


def test_audit_row_is_part_of_the_callers_transaction(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        audit.record(
            session,
            action="x",
            entity_type="y",
            entity_id=None,
            actor_id=None,
            actor_role=None,
            meta=audit.SYSTEM,
        )
        session.rollback()
    with session_factory() as session:
        assert session.query(AuditLog).count() == 0


@pytest.mark.parametrize(
    "statement",
    ["UPDATE audit_logs SET action = 'tampered'", "DELETE FROM audit_logs"],
    ids=["update", "delete"],
)
def test_audit_logs_are_append_only_ADMIN_R1(
    session_factory: sessionmaker[Session], statement: str
) -> None:
    _write_row(session_factory)
    with session_factory() as session, pytest.raises(DBAPIError, match="append-only"):
        session.execute(text(statement))
    with session_factory() as session:
        assert session.execute(select(AuditLog.action)).scalar_one() == "user.suspended"


@pytest.mark.parametrize(
    ("client_host", "expected_ip"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("2001:db8::1", "2001:db8::1"),
        ("testclient", None),
        (None, None),
    ],
)
def test_request_meta_keeps_only_real_ip_addresses(
    client_host: str | None, expected_ip: str | None
) -> None:
    assert RequestMeta.from_client("r", client_host) == RequestMeta("r", expected_ip)
