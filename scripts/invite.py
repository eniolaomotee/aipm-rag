"""Manage who may sign in, from the command line.

    python -m scripts.invite add student@example.edu [more@example.edu ...]
    python -m scripts.invite list
    python -m scripts.invite revoke student@example.edu
    python -m scripts.invite block someone@example.com
    python -m scripts.invite purge

The same operations as the admin routes of the API, done directly in the
application database, with the settings the API uses (`APP_DB_*`). Useful
before any admin can sign in, and for inviting a class at once.

`revoke` ends the address's sessions and cancels its unused links. `purge`
deletes expired links and sessions; the API also does that as it goes.

With open sign-in (`AIPM_AUTH_MODE=open`, the default) nobody needs an
invite, and an address is kept out by a revoked invite. `block` arranges
that whether or not the address was ever invited: it revokes the invite in
force, or records an invite and revokes it at once. `add` lets the address
back in.

Addresses in `AIPM_AUTH_ADMIN_EMAILS` are invited by configuration and need
no invite. No email is sent by this script: a person asks for their link on
the sign-in page.

Exit codes: 0 done, 1 nothing was changed for at least one address,
2 usage, 5 the application database cannot be used as configured.
"""

import argparse
import sys
from datetime import UTC, datetime

from sqlalchemy import select

from aipm_rag.app_database import AppDatabaseConfigurationError, open_app_engine
from aipm_rag.app_models import InviteDB
from aipm_rag.app_store import StorageUnavailable
from aipm_rag.database import create_session_factory
from aipm_rag.sign_in_store import (
    InviteExists,
    create_invite,
    list_invites,
    normalise_email,
    purge_expired,
    revoke_invite,
)

EXIT_OK = 0
EXIT_NOT_DONE = 1
EXIT_CONFIGURATION = 5
PAGE = 100


def day(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%d")


def minute(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def add(storage, addresses: list[str]) -> int:
    code = EXIT_OK

    for raw in addresses:
        email = normalise_email(raw)

        if email is None:
            print(f"not an email address: {raw!r}", file=sys.stderr)
            code = EXIT_NOT_DONE
            continue

        try:
            create_invite(storage, email)
        except InviteExists:
            print(f"already invited: {email}")
            code = EXIT_NOT_DONE
        else:
            print(f"invited: {email}")

    return code


def show(storage) -> int:
    cursor = None
    count = 0

    while True:
        page, cursor = list_invites(storage, PAGE, cursor)

        for invite in page:
            count += 1
            state = f"revoked {day(invite.revoked_at)}" if invite.revoked_at else "in force"
            last = minute(invite.last_sign_in_at) if invite.last_sign_in_at else "never"
            print(f"{invite.email}\t{state}\tinvited {day(invite.created_at)}\tlast sign-in {last}")

        if cursor is None:
            break

    print(f"{count} invite{'s' if count != 1 else ''}", file=sys.stderr)

    return EXIT_OK


def revoke(storage, addresses: list[str]) -> int:
    code = EXIT_OK

    for raw in addresses:
        email = normalise_email(raw)

        with storage() as session:
            invite_id = None if email is None else session.execute(
                select(InviteDB.id).where(InviteDB.email == email, InviteDB.revoked_at.is_(None))
            ).scalar_one_or_none()

        if invite_id is None:
            print(f"no invite in force: {raw}", file=sys.stderr)
            code = EXIT_NOT_DONE
            continue

        revoke_invite(storage, invite_id)
        print(f"revoked: {email}")

    return code


def block(storage, addresses: list[str]) -> int:
    """Shut addresses out of open sign-in, and end their sessions."""

    code = EXIT_OK

    for raw in addresses:
        email = normalise_email(raw)

        if email is None:
            print(f"not an email address: {raw}", file=sys.stderr)
            code = EXIT_NOT_DONE
            continue

        with storage() as session:
            rows = session.execute(
                select(InviteDB.id, InviteDB.revoked_at).where(InviteDB.email == email)
            ).all()

        in_force = [identifier for identifier, revoked_at in rows if revoked_at is None]

        if rows and not in_force:
            print(f"already blocked: {email}")
            continue

        revoke_invite(storage, in_force[0] if in_force else create_invite(storage, email).id)
        print(f"blocked: {email}")

    return code


def purge(storage) -> int:
    links, sessions = purge_expired(storage)
    print(f"deleted {links} expired link{'s' if links != 1 else ''} and "
          f"{sessions} expired session{'s' if sessions != 1 else ''}")

    return EXIT_OK


def main(argv: list[str] | None = None, storage=None) -> int:
    parser = argparse.ArgumentParser(description="Manage who may sign in to the PM Assistant.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("add", help="invite addresses").add_argument("email", nargs="+")
    commands.add_parser("list", help="list invites, newest first")
    commands.add_parser("revoke", help="revoke invites and end their sessions").add_argument("email", nargs="+")
    commands.add_parser(
        "block", help="keep addresses out of open sign-in and end their sessions"
    ).add_argument("email", nargs="+")
    commands.add_parser("purge", help="delete expired links and sessions")
    arguments = parser.parse_args(argv)

    try:
        if storage is None:
            storage = create_session_factory(open_app_engine())

        if arguments.command == "add":
            return add(storage, arguments.email)
        if arguments.command == "list":
            return show(storage)
        if arguments.command == "revoke":
            return revoke(storage, arguments.email)
        if arguments.command == "block":
            return block(storage, arguments.email)

        return purge(storage)
    except AppDatabaseConfigurationError as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return EXIT_CONFIGURATION
    except StorageUnavailable:
        # The driver's message can name the host and the user.
        print(
            "The application database could not be used. Is it running, and migrated "
            "(uv run alembic -c alembic_app.ini upgrade head)?",
            file=sys.stderr,
        )
        return EXIT_CONFIGURATION


if __name__ == "__main__":
    raise SystemExit(main())
