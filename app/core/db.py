"""Database engine, sessions and the ORM base (synchronous SQLAlchemy 2 + psycopg 3).

Synchronous on purpose: transaction boundaries and row locks stay simple to reason about and
test (see docs/DECISIONS.md). FastAPI runs sync endpoints in its threadpool.
"""

import time
from typing import Any

from sqlalchemy import Engine, MetaData, create_engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.metrics import DB_QUERIES

# Deterministic constraint names, so Alembic migrations can refer to them.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class for every ORM model."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def make_engine(database_url: str) -> Engine:
    engine = create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        connect_args={"connect_timeout": 3},
    )
    _time_queries(engine)
    return engine


_QUERY_KINDS = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})
_STARTED = "parkease_query_started"


def _kind(statement: str) -> str:
    word = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else ""
    if word == "WITH":  # a CTE: name it by what follows, roughly
        for kind in ("INSERT", "UPDATE", "DELETE"):
            if kind in statement.upper():
                return kind
        return "SELECT"
    return word if word in _QUERY_KINDS else "OTHER"


def _time_queries(engine: Engine) -> None:
    """spec 16.4: every statement's time in `parkease_db_query_duration_seconds` (by kind,
    never by text: statements carry no values here, but the label set must stay small)."""

    @event.listens_for(engine, "before_cursor_execute")
    def _start(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        conn.info.setdefault(_STARTED, []).append(time.perf_counter())

    def _stop(conn: Any, statement: str) -> None:
        started = conn.info.get(_STARTED)
        if started:
            DB_QUERIES.labels(_kind(statement)).observe(time.perf_counter() - started.pop())

    @event.listens_for(engine, "after_cursor_execute")
    def _done(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        _stop(conn, statement)

    @event.listens_for(engine, "handle_error")
    def _failed(context: Any) -> None:
        if context.connection is not None and context.statement is not None:
            _stop(context.connection, context.statement)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def database_is_ready(engine: Engine) -> bool:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError):
        return False
    return True
