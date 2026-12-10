"""Audit log (spec 6.4, AUTH-R4, ADMIN-R1).

Every administrative operation, and every operation that affects financial records, bookings
or access, writes one `audit_logs` row in the same transaction as the change: who (actor and
the role they acted in), what (action, entity), the state before and after, the request id and
the client IP. The table is append-only: a database trigger rejects UPDATE and DELETE.

Snapshots must not contain secrets (password hashes, tokens, OTPs, bank references).
"""

import ipaddress
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Text, func
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.db import Base


@dataclass(frozen=True)
class RequestMeta:
    """Where an operation came from, for audit rows. Built by the HTTP layer; services receive
    it as a plain value (they know nothing about HTTP)."""

    request_id: str | None = None
    ip: str | None = None

    @staticmethod
    def from_client(request_id: str | None, client_host: str | None) -> "RequestMeta":
        ip: str | None = None
        if client_host:
            try:
                ip = str(ipaddress.ip_address(client_host))
            except ValueError:
                ip = None  # e.g. the test client's "testclient"
        return RequestMeta(request_id=request_id, ip=ip)


SYSTEM = RequestMeta()


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # bigserial
    actor_id: Mapped[uuid.UUID | None]
    actor_role: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    entity_type: Mapped[str] = mapped_column(Text)
    entity_id: Mapped[str | None] = mapped_column(Text)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    request_id: Mapped[str | None] = mapped_column(Text)
    ip: Mapped[str | None] = mapped_column(INET)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def record(
    session: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: object,
    actor_id: uuid.UUID | None,
    actor_role: str | None,
    meta: RequestMeta,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    """Add an audit row to the caller's transaction (it commits or rolls back with it)."""
    session.add(
        AuditLog(
            actor_id=actor_id,
            actor_role=actor_role,
            action=action,
            entity_type=entity_type,
            entity_id=None if entity_id is None else str(entity_id),
            before=before,
            after=after,
            request_id=meta.request_id,
            ip=meta.ip,
        )
    )
