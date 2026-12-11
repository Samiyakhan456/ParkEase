"""Alembic environment: migrations run against DATABASE_URL (or sqlalchemy.url if given)."""

from sqlalchemy import create_engine, pool
from sqlalchemy.schema import SchemaItem

# Every model module is imported so autogenerate sees all tables.
import app.core.analytics
import app.core.audit
import app.core.idempotency
import app.core.jobs
import app.core.outbox
import app.core.platform_config
import app.modules.access.models
import app.modules.availability.models
import app.modules.booking.models
import app.modules.dispute.models
import app.modules.earnings.models
import app.modules.geo.models
import app.modules.host.models
import app.modules.identity.models
import app.modules.listing.models
import app.modules.notification.models
import app.modules.payment.models
import app.modules.review.models
import app.modules.risk.models  # noqa: F401
from alembic import context
from app.core.config import get_settings
from app.core.db import Base

config = context.config
database_url = config.get_main_option("sqlalchemy.url") or get_settings().database_url
target_metadata = Base.metadata

# Tables PostGIS creates for itself; autogenerate must not try to drop them.
_POSTGIS_TABLES = {"spatial_ref_sys"}
_POSTGIS_SCHEMAS = {"tiger", "tiger_data", "topology"}


def include_object(
    obj: SchemaItem, name: str | None, type_: str, reflected: bool, compare_to: SchemaItem | None
) -> bool:
    if type_ == "table" and reflected and compare_to is None:
        schema = getattr(obj, "schema", None)
        if name in _POSTGIS_TABLES or schema in _POSTGIS_SCHEMAS:
            return False
    return True


def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(database_url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
