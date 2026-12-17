"""Create the telemetry worker's MongoDB history store and its least-privilege writer user.

    uv run --env-file .env robofleet-telemetry-worker-db

Role in the architecture (Phase 2 step H1, decisions D1 to D3 of docs/roadmap/phase-2-plan.md):
the `telemetry` database belongs to the telemetry worker alone (single writer per store, ADR-0007).
This one-off setup command runs as a MongoDB administrator, by hand against compose or as the Helm
hook Job `telemetry-mongo-db`, so the running worker never needs admin rights. Steps, each
idempotent:
1. the time-series collection `telemetry.samples` is created if missing, with
   `timeField: ingested_at` (the worker's wall clock at insert, D3: the simulator's clock starts
   in the past, so a TTL on the event time would delete simulated documents at once),
   `metaField: meta`, `granularity: seconds` and `expireAfterSeconds` = TELEMETRY_HISTORY_TTL_S
   (default 30 days). If it exists, only its TTL is realigned (`collMod`); a collection with
   another shape cannot be converted, so the command stops (exit 1) instead of guessing;
2. the secondary index `{ meta.robot_id: 1, occurred_at: -1 }` (a robot's history by event time);
   not unique: time-series collections do not support unique indexes (dedupe lives in Redis, H3);
3. the custom role `telemetry_samples_writer` is created in the `telemetry` database, or its
   privileges are reset: the action `insert` on `telemetry.samples`, nothing else (no find,
   update, remove, drop, createIndex or createCollection; no other collection or database);
4. the user `telemetry_writer` is created in the `telemetry` database, or its password and roles
   are reset, with that single role (SCRAM-SHA-256).
The order matters: the collection first, then the role, then the user, so the writer never
exists before the time-series collection. That order is the only guard: MEASURED on mongo:8.0.40,
the `insert` action alone lets an insert into a MISSING `samples` create it implicitly, as a plain
collection (no TTL), and no privilege can forbid that. If an administrator drops `samples` while
the worker runs, the next run of this command detects the plain collection and stops (exit 1).

Nothing writes samples yet: the worker's batched history writes are step H2.
It reads TELEMETRY_MONGO_ADMIN_URL (an administrator, never the writer) and gives the writer
TELEMETRY_MONGO_WRITER_PASSWORD. The URL and the password are never printed.
Exit codes: 0 on success, 2 when a variable is missing or invalid, 1 when MongoDB refused a step
(only the error class is printed) or the existing collection has another shape.
"""

import argparse
import enum
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.database import Database
from pymongo.errors import ConfigurationError, InvalidURI, PyMongoError
from pymongo.synchronous.uri_parser import parse_uri

PROG = "robofleet-telemetry-worker-db"
ENV_PREFIX = "TELEMETRY_"

TELEMETRY_DATABASE = "telemetry"
SAMPLES_COLLECTION = "samples"
WRITER_USER = "telemetry_writer"
WRITER_ROLE = "telemetry_samples_writer"
TIME_FIELD = "ingested_at"
META_FIELD = "meta"
GRANULARITY = "seconds"
ROBOT_HISTORY_INDEX = "meta_robot_id_occurred_at"
ROBOT_HISTORY_KEYS = [("meta.robot_id", ASCENDING), ("occurred_at", DESCENDING)]

DEFAULT_HISTORY_TTL_S = 30 * 24 * 3600  # 2_592_000 s, D3
MIN_HISTORY_TTL_S = 60
MAX_HISTORY_TTL_S = 366 * 24 * 3600
MIN_WRITER_PASSWORD_CHARS = 12

# Published in `.env.example`, so not secrets: refused unless TELEMETRY_ALLOW_DEV_SECRETS=true says
# "dev machine" (the same rule as the fleet agent's setup commands).
PUBLISHED_DEV_WRITER_PASSWORD = "telemetry-mongo-writer-dev-only"  # noqa: S105
PUBLISHED_DEV_MONGO_ROOT_PASSWORD = "mongo-dev-only"  # noqa: S105

Document = dict[str, Any]


class SetupConflictError(Exception):
    """The existing collection cannot be brought to the expected shape without losing data."""


class SamplesAction(enum.Enum):
    CREATE = "created"
    UPDATE_TTL = "ttl updated"
    UNCHANGED = "unchanged"


def _mongo_uri(value: SecretStr) -> dict[str, Any]:
    """A `mongodb://` URL as pymongo parses it (no network I/O for this scheme).

    Raises ValueError with a fixed message: never the URL or the parser's text (it can quote the
    password)."""
    raw = value.get_secret_value()
    if not raw.isascii():
        raise ValueError("must be ASCII (percent-encode other characters)")
    if not raw.startswith("mongodb://"):
        raise ValueError("must be a mongodb:// URL (mongodb+srv:// is not accepted)")
    try:
        parsed = parse_uri(raw)
    except (InvalidURI, ConfigurationError, ValueError):
        raise ValueError("is not a valid MongoDB connection URL") from None
    if "localhost" in [str(host).lower() for host, _port in parsed["nodelist"]]:
        raise ValueError("use 127.0.0.1, not localhost")
    return dict(parsed)


class MongoSetupSettings(BaseSettings):
    """What `robofleet-telemetry-worker-db` needs, and ONLY it. The running worker's own settings
    (`config.py`) do not read these variables; on a dev machine they may still sit in its process
    environment, because both commands load the same `.env`."""

    # hide_input_in_errors: a ValidationError's own text would otherwise quote the rejected value
    # (a password, an admin URL), for anyone who prints or logs the exception.
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
    )

    allow_dev_secrets: bool = False  # declared FIRST: the validators below read it
    mongo_admin_url: SecretStr | None = None
    mongo_writer_password: SecretStr | None = None
    history_ttl_s: int = Field(
        default=DEFAULT_HISTORY_TTL_S, ge=MIN_HISTORY_TTL_S, le=MAX_HISTORY_TTL_S
    )

    @field_validator("mongo_admin_url")
    @classmethod
    def _admin_url(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None:
            return None
        parsed = _mongo_uri(value)
        if parsed["username"] in (None, WRITER_USER):
            raise ValueError(f"must name an administrator, not {WRITER_USER} or nobody")
        if parsed["password"] == PUBLISHED_DEV_MONGO_ROOT_PASSWORD and not info.data.get(
            "allow_dev_secrets"
        ):
            raise ValueError(
                "uses the published dev-only root password; choose another, or set "
                "TELEMETRY_ALLOW_DEV_SECRETS=true on a dev machine"
            )
        return value

    @field_validator("mongo_writer_password")
    @classmethod
    def _writer_password(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None:
            return None
        password = value.get_secret_value()
        if len(password) < MIN_WRITER_PASSWORD_CHARS:
            raise ValueError(f"must be at least {MIN_WRITER_PASSWORD_CHARS} characters")
        if password == PUBLISHED_DEV_WRITER_PASSWORD and not info.data.get("allow_dev_secrets"):
            raise ValueError(
                "is the published dev-only example; choose another, or set "
                "TELEMETRY_ALLOW_DEV_SECRETS=true on a dev machine"
            )
        return value


def describe_errors(error: ValidationError) -> list[str]:
    """One line per invalid variable, named as in the environment, never with its value."""
    lines = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        name = ENV_PREFIX + "_".join(str(part) for part in item["loc"]).upper()
        lines.append(f"{name}: {item['msg']}")
    return lines


def plan_samples(info: Mapping[str, Any] | None, ttl_s: int) -> SamplesAction:
    """What to do with `samples`, given its `listCollections` entry (None when it is missing)."""
    if info is None:
        return SamplesAction.CREATE
    where = f"{TELEMETRY_DATABASE}.{SAMPLES_COLLECTION}"
    if info.get("type") != "timeseries":
        raise SetupConflictError(f"{where} exists but is not a time-series collection")
    options = info.get("options", {})
    timeseries = options.get("timeseries", {})
    # Only these three: MongoDB adds others (bucketMaxSpanSeconds...) that we do not set.
    expected = {"timeField": TIME_FIELD, "metaField": META_FIELD, "granularity": GRANULARITY}
    for key, wanted in expected.items():
        if timeseries.get(key) != wanted:
            raise SetupConflictError(
                f"{where} has {key}={timeseries.get(key)!r}, expected {wanted!r}; "
                "it cannot be changed in place (drop the collection to recreate it)"
            )
    if options.get("expireAfterSeconds") != ttl_s:
        return SamplesAction.UPDATE_TTL
    return SamplesAction.UNCHANGED


def ensure_samples(database: Database[Document], ttl_s: int) -> SamplesAction:
    found = list(database.list_collections(filter={"name": SAMPLES_COLLECTION}))
    action = plan_samples(found[0] if found else None, ttl_s)
    if action is SamplesAction.CREATE:
        database.create_collection(
            SAMPLES_COLLECTION,
            timeseries={
                "timeField": TIME_FIELD,
                "metaField": META_FIELD,
                "granularity": GRANULARITY,
            },
            expireAfterSeconds=ttl_s,
        )
    elif action is SamplesAction.UPDATE_TTL:
        # A time-series collMod takes no other option in the same command (MongoDB manual).
        database.command("collMod", SAMPLES_COLLECTION, expireAfterSeconds=ttl_s)
    database[SAMPLES_COLLECTION].create_index(ROBOT_HISTORY_KEYS, name=ROBOT_HISTORY_INDEX)
    return action


def writer_privileges() -> list[Document]:
    """`insert` on the time-series collection only. Its buckets (`system.buckets.samples`) need
    no privilege of their own: MongoDB checks the action on the collection the client names
    (Testcontainers-tested on mongo:8.0.40 with `insert_many`)."""
    resource = {"db": TELEMETRY_DATABASE, "collection": SAMPLES_COLLECTION}
    return [{"resource": resource, "actions": ["insert"]}]


def ensure_writer_role(database: Database[Document]) -> None:
    found = database.command("rolesInfo", WRITER_ROLE)["roles"]
    command = "updateRole" if found else "createRole"
    database.command(command, WRITER_ROLE, privileges=writer_privileges(), roles=[])


def ensure_writer_user(database: Database[Document], password: str) -> None:
    roles = [{"role": WRITER_ROLE, "db": TELEMETRY_DATABASE}]
    found = database.command("usersInfo", WRITER_USER)["users"]
    command = "updateUser" if found else "createUser"
    database.command(command, WRITER_USER, pwd=password, roles=roles, mechanisms=["SCRAM-SHA-256"])


def apply_all(admin_url: str, writer_password: str, ttl_s: int) -> list[str]:
    """Run every step; returns what was applied (no secret in it)."""
    client: MongoClient[Document] = MongoClient(
        admin_url, serverSelectionTimeoutMS=5_000, appname=PROG
    )
    with client:
        database = client[TELEMETRY_DATABASE]
        # Collection, then role, then user: the writer never exists before the time-series
        # collection it is allowed to insert into.
        action = ensure_samples(database, ttl_s)
        ensure_writer_role(database)
        ensure_writer_user(database, writer_password)
    return [
        f"collection {SAMPLES_COLLECTION} ({action.value}, ttl {ttl_s} s)",
        f"index {ROBOT_HISTORY_INDEX}",
        f"role {WRITER_ROLE}",
        f"user {WRITER_USER}",
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Create the telemetry history store (MongoDB) and its writer user.",
    )
    parser.parse_args(argv)
    try:
        settings = MongoSetupSettings()
    except ValidationError as error:
        for line in describe_errors(error):
            print(f"{PROG}: error: {line}", file=sys.stderr)
        return 2
    if settings.mongo_admin_url is None or settings.mongo_writer_password is None:
        for name, value in (
            ("TELEMETRY_MONGO_ADMIN_URL", settings.mongo_admin_url),
            ("TELEMETRY_MONGO_WRITER_PASSWORD", settings.mongo_writer_password),
        ):
            if value is None:
                print(f"{PROG}: error: {name} is not set", file=sys.stderr)
        return 2
    try:
        applied = apply_all(
            settings.mongo_admin_url.get_secret_value(),
            settings.mongo_writer_password.get_secret_value(),
            settings.history_ttl_s,
        )
    except SetupConflictError as error:
        print(f"{PROG}: error: {error}", file=sys.stderr)
        return 1
    except PyMongoError as error:
        print(f"{PROG}: error: MongoDB refused a step ({type(error).__name__})", file=sys.stderr)
        return 1
    for name in applied:
        print(f"applied {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
