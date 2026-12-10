"""The Alembic baseline enables the extensions later gates depend on."""

from sqlalchemy import create_engine, text

from alembic import command
from tests.conftest import alembic_config


def _extensions(database_url: str) -> set[str]:
    engine = create_engine(database_url)
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT extname FROM pg_extension")).scalars().all()
    engine.dispose()
    return set(rows)


def test_baseline_enables_postgis_and_btree_gist(database_url: str) -> None:
    assert {"postgis", "btree_gist"} <= _extensions(database_url)


def test_postgis_works(database_url: str) -> None:
    engine = create_engine(database_url)
    with engine.connect() as connection:
        # Gateway of India to Chhatrapati Shivaji Terminus, roughly 1.8 km apart.
        metres = connection.execute(
            text(
                "SELECT ST_Distance("
                "ST_SetSRID(ST_MakePoint(72.8347, 18.9220), 4326)::geography, "
                "ST_SetSRID(ST_MakePoint(72.8355, 18.9398), 4326)::geography)"
            )
        ).scalar_one()
    engine.dispose()
    assert 1_800 < metres < 2_100


def test_downgrade_and_upgrade_round_trip(database_url: str) -> None:
    config = alembic_config(database_url)
    command.downgrade(config, "base")
    assert not {"postgis", "btree_gist"} & _extensions(database_url)
    command.upgrade(config, "head")
    assert {"postgis", "btree_gist"} <= _extensions(database_url)
