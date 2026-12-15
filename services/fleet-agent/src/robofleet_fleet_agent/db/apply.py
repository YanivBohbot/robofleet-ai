"""Apply the fleet agent's migration and demo seed: `robofleet-fleet-agent-db`.

    uv run --env-file .env robofleet-fleet-agent-db            # migration + demo seed
    uv run --env-file .env robofleet-fleet-agent-db --no-seed  # migration only

Role in the architecture: the only writer of the `fleet_agent` schema's structure and demo rows.
The agent's tools only read it, except one: a work order a human approved is inserted by the
running agent through its INSERT-only role (ADR-0020). The schema still has one writing service,
the fleet agent (CLAUDE.md constraint 4).

It connects as the schema OWNER with `FLEET_AGENT_DB_ADMIN_URL` (never a runtime URL, and there
is no fallback to one) and runs, each in one transaction:
- the SQL files of `db/migrations/` in name order, then `db/seed/` unless `--no-seed`;
- the read-only login role `fleet_agent_reader`, with `FLEET_AGENT_DB_READER_PASSWORD`
  (`db/reader_role.py`);
- when `FLEET_AGENT_DB_WRITER_PASSWORD` is set, the INSERT-only role of approved maintenance work
  orders, `fleet_agent_work_order_writer` (`db/writer_role.py`, ADR-0020). Optional, so a setup
  without the maintenance copilot keeps working (without the writer the agent gets no proposal
  tool).
Every step is idempotent, so running it twice is safe. URLs and passwords are never printed.

Exit codes: 0 on success, 2 when a variable is missing or invalid, 1 when the database refused a
step (only the error class is printed).
"""

import argparse
import sys
from collections.abc import Sequence
from importlib import resources
from importlib.resources.abc import Traversable

import psycopg
from pydantic import ValidationError

from ..config.settings import READER_ROLE, WRITER_ROLE, DbAdminSettings, describe_errors
from .reader_role import ensure_reader_role
from .writer_role import ensure_writer_role

PROG = "robofleet-fleet-agent-db"


def sql_files(folder: str) -> list[Traversable]:
    root = resources.files("robofleet_fleet_agent.db").joinpath(folder)
    return sorted(
        (item for item in root.iterdir() if item.name.endswith(".sql")), key=lambda f: f.name
    )


def apply_files(
    admin_url: str,
    files: Sequence[Traversable],
    *,
    reader_password: str | None = None,
    writer_password: str | None = None,
) -> list[str]:
    """Run each file in its own transaction, then the roles whose password is given.

    Returns the names of the steps applied."""
    applied = []
    with psycopg.connect(admin_url, connect_timeout=5) as connection:
        for sql_file in files:
            with connection.transaction():
                # Trusted, version-controlled SQL files of this package, never user input. Sent
                # without parameters, so a file may hold several statements.
                connection.execute(sql_file.read_bytes())
            applied.append(sql_file.name)
        if reader_password is not None:
            ensure_reader_role(connection, reader_password)
            applied.append(f"role {READER_ROLE}")
        if writer_password is not None:
            ensure_writer_role(connection, writer_password)
            applied.append(f"role {WRITER_ROLE}")
    return applied


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=PROG, description="Apply the fleet agent's SQL migration and demo seed."
    )
    parser.add_argument("--no-seed", action="store_true", help="apply the migrations only")
    args = parser.parse_args(argv)
    try:
        settings = DbAdminSettings()
    except ValidationError as error:
        for line in describe_errors(error):
            print(f"{PROG}: error: {line}", file=sys.stderr)
        return 2
    missing = [
        name
        for name, value in (
            ("FLEET_AGENT_DB_ADMIN_URL", settings.db_admin_url),
            ("FLEET_AGENT_DB_READER_PASSWORD", settings.db_reader_password),
        )
        if value is None
    ]
    if settings.db_admin_url is None or settings.db_reader_password is None:
        for name in missing:
            print(f"{PROG}: error: {name} is not set", file=sys.stderr)
        return 2
    files = sql_files("migrations") + ([] if args.no_seed else sql_files("seed"))
    try:
        applied = apply_files(
            settings.db_admin_url.get_secret_value(),
            files,
            reader_password=settings.db_reader_password.get_secret_value(),
            writer_password=None
            if settings.db_writer_password is None
            else settings.db_writer_password.get_secret_value(),
        )
    except psycopg.Error as error:
        print(
            f"{PROG}: error: the database refused a step ({type(error).__name__})", file=sys.stderr
        )
        return 1
    for name in applied:
        print(f"applied {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
