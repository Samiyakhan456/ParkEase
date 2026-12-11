"""`Idempotency-Key` handling (spec 6.4, 14.1) for operations that create inventory or money
effects.

The key row is written in the same transaction as the operation and its response, so it
exists if and only if the operation committed:

  * a retry with the same key and body gets the stored response, and nothing happens twice;
  * the same key with a different body is refused (`422 IDEMPOTENCY_KEY_REUSED`);
  * a concurrent request with the same key waits on the key's unique index until the first
    commits (then it gets the stored response) or rolls back (then it runs itself);
  * a failed operation (an error response) leaves no key behind, so the client may retry.

Keys expire after 24 hours (spec 13); the worker deletes expired ones (`purge_expired`). Redis
may front this table in Gate 8; the table stays authoritative.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, Index, Text, delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core import clock
from app.core.db import Base
from app.core.errors import AppError

DEFAULT_TTL = timedelta(hours=24)
KEY_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (Index("idempotency_keys_expires_idx", "expires_at"),)

    scope: Mapped[str] = mapped_column(Text, primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    request_hash: Mapped[str] = mapped_column(Text)
    response_code: Mapped[int | None]
    response_body: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


@dataclass(frozen=True)
class StoredResponse:
    status_code: int
    body: dict[str, Any]


def check_key(key: str | None) -> str:
    """The header is required and must look like a key (8-128 of A-Z a-z 0-9 _ . : -)."""
    if key is None:
        raise AppError(
            "VALIDATION_ERROR",
            "The Idempotency-Key header is required: send a new random value (a UUID) for "
            "each new request, and the same value when retrying it.",
            422,
        )
    if not KEY_PATTERN.match(key):
        raise AppError(
            "VALIDATION_ERROR",
            "The Idempotency-Key header must be 8-128 letters, digits or _ . : - characters.",
            422,
        )
    return key


def fingerprint(document: Any) -> str:
    """A stable hash of a JSON-compatible request body."""
    raw = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def begin(
    session: Session, scope: str, key: str, request_hash: str, ttl: timedelta = DEFAULT_TTL
) -> StoredResponse | None:
    """Claim `key` within `scope` for the current transaction (None: go ahead), or return the
    response stored by an earlier request with the same key and body."""
    now = clock.now()
    claimed = session.execute(
        pg_insert(IdempotencyRecord)
        .values(
            scope=scope, key=key, request_hash=request_hash, created_at=now, expires_at=now + ttl
        )
        .on_conflict_do_nothing(index_elements=["scope", "key"])
        .returning(IdempotencyRecord.key)
    ).first()
    if claimed is not None:
        return None
    record = session.execute(
        select(IdempotencyRecord)
        .where(IdempotencyRecord.scope == scope, IdempotencyRecord.key == key)
        .with_for_update()
    ).scalar_one()
    if record.expires_at <= now:  # an expired key is a new request
        record.request_hash = request_hash
        record.response_code = None
        record.response_body = None
        record.created_at = now
        record.expires_at = now + ttl
        session.flush()
        return None
    if record.request_hash != request_hash:
        raise AppError(
            "IDEMPOTENCY_KEY_REUSED",
            "This Idempotency-Key was already used for a different request. "
            "Send a new key for a new request.",
            422,
        )
    if record.response_code is None or record.response_body is None:
        # Keys commit together with their response, so this cannot happen.
        raise RuntimeError("idempotency key stored without a response")
    return StoredResponse(record.response_code, record.response_body)


def finish(session: Session, scope: str, key: str, status_code: int, body: dict[str, Any]) -> None:
    """Store the response with the key (before the operation's commit)."""
    session.execute(
        update(IdempotencyRecord)
        .where(IdempotencyRecord.scope == scope, IdempotencyRecord.key == key)
        .values(response_code=status_code, response_body=body)
    )


def purge_expired(session: Session, *, batch: int = 1000) -> int:
    """The clean-up job: delete expired keys, a batch at a time. A request that is reusing an
    expired key holds its row lock, so locked rows are skipped. Returns how many were
    deleted."""
    rows = session.execute(
        select(IdempotencyRecord.scope, IdempotencyRecord.key)
        .where(IdempotencyRecord.expires_at <= clock.now())
        .limit(batch)
        .with_for_update(skip_locked=True)
    ).all()
    if not rows:
        return 0
    session.execute(
        delete(IdempotencyRecord).where(
            tuple_(IdempotencyRecord.scope, IdempotencyRecord.key).in_(
                [(row.scope, row.key) for row in rows]
            )
        )
    )
    return len(rows)
