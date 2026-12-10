"""Operator commands for Identity.

    python -m app.modules.identity.cli create-admin --email ops@example.com --name "Ops"

The password is read from the terminal (never from arguments, so it stays out of shell history
and process lists). `make create-admin email=... name=...` runs this in the api container.
"""

import argparse
import getpass
import sys
from collections.abc import Callable, Sequence

from app.core.config import get_settings
from app.core.db import make_engine, make_session_factory
from app.core.errors import AppError
from app.modules.identity import service


def create_admin(
    email: str, name: str, *, database_url: str, prompt: Callable[[str], str] = getpass.getpass
) -> int:
    email = email.strip().lower()
    engine = make_engine(database_url)
    try:
        with make_session_factory(engine)() as session:
            password: str | None = None
            if service.find_user_id_by_email(session, email) is None:
                password = prompt("Password for the new admin (at least 10 characters): ")
                if prompt("Repeat the password: ") != password:
                    print("The passwords do not match.", file=sys.stderr)
                    return 1
            try:
                user_id, created = service.create_admin(
                    session, email=email, name=name, password=password
                )
            except AppError as exc:
                print(exc.message, file=sys.stderr)
                return 1
    finally:
        engine.dispose()
    if created:
        print(f"Created admin {email} ({user_id}).")
    else:
        print(
            f"Granted ADMIN to the existing account {email} ({user_id}); its password is unchanged."
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.modules.identity.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create an admin, or make a user an admin")
    admin.add_argument("--email", required=True)
    admin.add_argument("--name", default="ParkEase admin")
    args = parser.parse_args(argv)
    return create_admin(args.email, args.name, database_url=get_settings().database_url)


if __name__ == "__main__":
    sys.exit(main())
