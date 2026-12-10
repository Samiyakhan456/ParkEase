"""Operator commands for Access.

    python -m app.modules.access.cli create-scanner --listing <listing id> \
        [--gate "Main gate"] [--name "Guard phone"]

Creates a scanner device at the listing's gate (making the gate if needed) and prints its key
once: the key is stored only as a hash. `make create-scanner listing=...` runs this in the api
container. Hosts will do this on a gates page in a later gate (DECISIONS D58).
"""

import argparse
import sys
import uuid
from collections.abc import Sequence

from app.core.config import get_settings
from app.core.db import make_engine, make_session_factory
from app.core.errors import AppError
from app.modules.access import service


def create_scanner(listing: str, gate: str, name: str, *, database_url: str) -> int:
    try:
        listing_id = uuid.UUID(listing)
    except ValueError:
        print("--listing must be a listing id (a UUID).", file=sys.stderr)
        return 1
    engine = make_engine(database_url)
    try:
        with make_session_factory(engine)() as session:
            try:
                made = service.create_scanner_for_listing(session, listing_id, gate, name)
            except AppError as exc:
                print(exc.message, file=sys.stderr)
                return 1
    finally:
        engine.dispose()
    print(f'Scanner "{name}" at gate "{made.gate_name}" of "{made.listing_title}".')
    print(f"Device {made.device_id}, gate {made.gate_id}.")
    print("Its key, shown this once (enter it on /scanner/):")
    print(made.api_key)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.modules.access.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    scanner = commands.add_parser("create-scanner", help="add a scanner device to a listing")
    scanner.add_argument("--listing", required=True, help="the listing's id")
    scanner.add_argument("--gate", default="Main gate")
    scanner.add_argument("--name", default="Guard phone")
    args = parser.parse_args(argv)
    return create_scanner(
        args.listing, args.gate, args.name, database_url=get_settings().database_url
    )


if __name__ == "__main__":
    sys.exit(main())
