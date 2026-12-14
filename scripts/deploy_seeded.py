"""Exit 0 when the demo data is already in the database, 1 when it is not (D91).

`scripts/render_start.sh` calls this on every start, so a deployment that wakes from sleep
does not run the seed again. It asks what the seed itself asks before replaying the
activity (which comes after the hosts, listings and demo accounts), so skipping here
changes nothing the seed would have done.
"""

import sys

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.db import make_engine
from scripts.seed_activity import _already_seeded, driver_ids


def main() -> int:
    engine = make_engine(get_settings().database_url)
    try:
        return 0 if _already_seeded(engine, driver_ids(50)) else 1
    except SQLAlchemyError:
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
