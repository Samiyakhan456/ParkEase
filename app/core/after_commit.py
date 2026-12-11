"""Work to do once the current transaction has committed (spec 13: Redis mirrors what the
database already holds, so it is written only after the commit, and never when the transaction
rolls back). Callbacks are best effort: one that fails is logged and the others still run."""

from collections.abc import Callable

from sqlalchemy import event
from sqlalchemy.orm import Session, SessionTransaction

from app.core.logging import get_logger

log = get_logger("app.after_commit")

_KEY = "after_commit"


def after_commit(session: Session, callback: Callable[[], None]) -> None:
    """Run `callback` after the session's current transaction commits."""
    session.info.setdefault(_KEY, []).append(callback)


@event.listens_for(Session, "after_commit")
def _run(session: Session) -> None:
    for callback in session.info.pop(_KEY, []):
        try:
            callback()
        except Exception:  # best effort by design: the commit already happened
            log.exception("after_commit.failed")


@event.listens_for(Session, "after_transaction_end")
def _drop(session: Session, transaction: SessionTransaction) -> None:
    """The outer transaction ended without a commit (a savepoint ending changes nothing)."""
    if transaction.parent is None:
        session.info.pop(_KEY, None)
