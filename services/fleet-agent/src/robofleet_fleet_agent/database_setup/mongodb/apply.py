"""Create the agent's MongoDB collections, seed them, set up the MCP reader user.

    uv run --env-file .env robofleet-fleet-agent-mongo-db            # collections, seed, user
    uv run --env-file .env robofleet-fleet-agent-mongo-db --no-seed  # collections, user

The ONLY writer of the `fleet_agent` MongoDB database (CLAUDE.md constraint 4). Each step is
idempotent: collections with their `$jsonSchema` validator and unique key (`collections.py`),
the FICTIONAL documents upserted with `$setOnInsert` (`demo_documents.py`), and the user
`fleet_agent_mcp_reader` with the single role `read` on that database (SCRAM-SHA-256).

- Connects with `FLEET_AGENT_MONGO_ADMIN_URL` (an administrator); never prints URL or password.
- Exit codes: 0 success, 2 a variable missing or invalid, 1 MongoDB refused a step (class only).
"""

import argparse
import sys
from collections.abc import Sequence

from pydantic import ValidationError
from pymongo import ASCENDING, MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from ...config.settings import describe_errors
from ...config.setup_settings import MongoAdminSettings
from ...config.store_roles import MONGO_DATABASE, MONGO_READER_USER
from .collections import COLLECTIONS, CollectionSpec
from .demo_documents import DEMO_DOCUMENTS

PROG = "robofleet-fleet-agent-mongo-db"
Document = dict[str, object]


def ensure_collection(database: Database[Document], spec: CollectionSpec) -> None:
    if spec.name in database.list_collection_names(filter={"name": spec.name}):
        database.command(
            "collMod",
            spec.name,
            validator=spec.validator,
            validationLevel="strict",
            validationAction="error",
        )
    else:
        database.create_collection(
            spec.name,
            validator=spec.validator,
            validationLevel="strict",
            validationAction="error",
        )
    database[spec.name].create_index(
        [(field, ASCENDING) for field in spec.unique_key],
        unique=True,
        name=f"{spec.name}_natural_key",
    )


def seed_collection(database: Database[Document], spec: CollectionSpec) -> int:
    """Upsert the demo documents; returns how many were new."""
    inserted = 0
    for document in DEMO_DOCUMENTS[spec.name]:
        key = {field: document[field] for field in spec.unique_key}
        result = database[spec.name].update_one(key, {"$setOnInsert": document}, upsert=True)
        inserted += 0 if result.upserted_id is None else 1
    return inserted


def ensure_reader_user(database: Database[Document], password: str) -> None:
    roles = [{"role": "read", "db": MONGO_DATABASE}]
    found = database.command("usersInfo", MONGO_READER_USER)["users"]
    command = "updateUser" if found else "createUser"
    database.command(
        command, MONGO_READER_USER, pwd=password, roles=roles, mechanisms=["SCRAM-SHA-256"]
    )


def apply_all(admin_url: str, reader_password: str, *, seed: bool) -> list[str]:
    """Run every step; returns the names of the steps applied."""
    applied = []
    client: MongoClient[Document] = MongoClient(
        admin_url, serverSelectionTimeoutMS=5_000, appname=PROG
    )
    with client:
        database = client[MONGO_DATABASE]
        for spec in COLLECTIONS:
            ensure_collection(database, spec)
            applied.append(f"collection {spec.name}")
        if seed:
            for spec in COLLECTIONS:
                new = seed_collection(database, spec)
                applied.append(f"seed {spec.name} ({new} new)")
        ensure_reader_user(database, reader_password)
        applied.append(f"user {MONGO_READER_USER}")
    return applied


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=PROG, description="Create, seed and secure the fleet agent's MongoDB database."
    )
    parser.add_argument("--no-seed", action="store_true", help="skip the demo documents")
    args = parser.parse_args(argv)
    try:
        settings = MongoAdminSettings()
    except ValidationError as error:
        for line in describe_errors(error):
            print(f"{PROG}: error: {line}", file=sys.stderr)
        return 2
    if settings.mongo_admin_url is None or settings.mongo_reader_password is None:
        for name, value in (
            ("FLEET_AGENT_MONGO_ADMIN_URL", settings.mongo_admin_url),
            ("FLEET_AGENT_MONGO_READER_PASSWORD", settings.mongo_reader_password),
        ):
            if value is None:
                print(f"{PROG}: error: {name} is not set", file=sys.stderr)
        return 2
    try:
        applied = apply_all(
            settings.mongo_admin_url.get_secret_value(),
            settings.mongo_reader_password.get_secret_value(),
            seed=not args.no_seed,
        )
    except PyMongoError as error:
        print(f"{PROG}: error: MongoDB refused a step ({type(error).__name__})", file=sys.stderr)
        return 1
    for name in applied:
        print(f"applied {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
