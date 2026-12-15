"""Create the fleet agent's MongoDB collections, seed them, and set up the MCP reader user.

    uv run --env-file .env robofleet-fleet-agent-mongo-db            # collections, seed, user
    uv run --env-file .env robofleet-fleet-agent-mongo-db --no-seed  # collections, user

Role in the architecture: the ONLY writer of the `fleet_agent` MongoDB database (single writer per
store, CLAUDE.md constraint 4). The running agent only reads it, through the official MongoDB MCP
server logged in as `fleet_agent_mcp_reader` (ADR-0019). Steps, each idempotent:
1. each collection of `mongo/collections.py` is created with its `$jsonSchema` validator, or its
   validator is updated (`collMod`), and its natural key gets a unique index;
2. unless `--no-seed`, the FICTIONAL documents of `mongo/demo_documents.py` are upserted on their
   natural key with `$setOnInsert` (a document already there is left as it is);
3. the user `fleet_agent_mcp_reader` is created in the `fleet_agent` database, or its password
   and roles are reset, with the single built-in role `read` on that database (SCRAM-SHA-256).

It connects with `FLEET_AGENT_MONGO_ADMIN_URL` (an administrator, never the reader) and gives the
reader `FLEET_AGENT_MONGO_READER_PASSWORD`. The URL and the password are never printed.
Exit codes: 0 on success, 2 when a variable is missing or invalid, 1 when MongoDB refused a step
(only the error class is printed).
"""

import argparse
import sys
from collections.abc import Sequence

from pydantic import ValidationError
from pymongo import ASCENDING, MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from ..config.settings import (
    MONGO_DATABASE,
    MONGO_READER_USER,
    MongoAdminSettings,
    describe_errors,
)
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
