"""Settings of the two setup commands, which the running agent never loads.

`DbAdminSettings` is read only by `robofleet-fleet-agent-db` (`postgres_setup/apply.py`) and
`MongoAdminSettings` only by `robofleet-fleet-agent-mongo-db` (`mongo_setup/apply.py`). They hold
the owner/administrator connections and the passwords given to the agent's login roles.

- The passwords published in `.env.example` are refused unless `FLEET_AGENT_ALLOW_DEV_SECRETS=true`
  says "dev machine"; `allow_dev_secrets` precedes the fields whose validators read it.
- No fallback to `FLEET_AGENT_DATABASE_URL`: the runtime URL is the reader, which cannot migrate.
"""

from pydantic import SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings

from .connection_urls import mongo_uri, postgres_conninfo
from .settings import SETTINGS_CONFIG
from .store_roles import MONGO_READER_USER, READER_ROLE, WRITER_ROLE

MIN_ROLE_PASSWORD_CHARS = 12
# The example passwords published in `.env.example`. Anyone can read them, so the setup commands
# refuse them unless FLEET_AGENT_ALLOW_DEV_SECRETS=true. Not secrets: the very values refused.
PUBLISHED_DEV_READER_PASSWORD = "fleet-agent-reader-dev-only"  # noqa: S105
PUBLISHED_DEV_WRITER_PASSWORD = "fleet-agent-writer-dev-only"  # noqa: S105  (same rule)
PUBLISHED_DEV_MONGO_READER_PASSWORD = "fleet-agent-mongo-reader-dev-only"  # noqa: S105
# The compose root password published in `.env.example` (MONGO_INITDB_ROOT_PASSWORD): refused in
# the seed command's admin URL like the others (not a secret).
PUBLISHED_DEV_MONGO_ROOT_PASSWORD = "mongo-dev-only"  # noqa: S105


class DbAdminSettings(BaseSettings):
    """What `robofleet-fleet-agent-db` needs, and ONLY it: the owner's connection and the
    passwords to give the reader (and optional writer) role."""

    model_config = SETTINGS_CONFIG

    db_admin_url: SecretStr | None = None
    # Declared BEFORE the password: pydantic validates fields in order, so the password's
    # validator can read this flag from `info.data`.
    allow_dev_secrets: bool = False
    db_reader_password: SecretStr | None = None
    # Optional (ADR-0020): set, the command also creates the INSERT-only work-order role.
    db_writer_password: SecretStr | None = None

    @field_validator("db_admin_url")
    @classmethod
    def _admin_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and postgres_conninfo(value).get("user") in (READER_ROLE, WRITER_ROLE):
            raise ValueError("must be the schema owner, not one of the agent's runtime roles")
        return value

    @field_validator("db_reader_password")
    @classmethod
    def _reader_password(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        return check_role_password(value, PUBLISHED_DEV_READER_PASSWORD, info)

    @field_validator("db_writer_password")
    @classmethod
    def _writer_password(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        return check_role_password(value, PUBLISHED_DEV_WRITER_PASSWORD, info)


def check_role_password(
    value: SecretStr | None, published_dev_value: str, info: ValidationInfo
) -> SecretStr | None:
    """At least 12 characters, and not the published example unless the dev flag says so."""
    if value is None:
        return None
    password = value.get_secret_value()
    if len(password) < MIN_ROLE_PASSWORD_CHARS:
        raise ValueError(f"must be at least {MIN_ROLE_PASSWORD_CHARS} characters")
    if password == published_dev_value and not info.data.get("allow_dev_secrets"):
        raise ValueError(
            "is the published dev-only example; choose another, or set "
            "FLEET_AGENT_ALLOW_DEV_SECRETS=true on a dev machine"
        )
    return value


class MongoAdminSettings(BaseSettings):
    """What `robofleet-fleet-agent-mongo-db` needs, and ONLY it: an administrator's connection
    and the password to give the MCP reader. The running agent never loads these."""

    model_config = SETTINGS_CONFIG

    allow_dev_secrets: bool = False  # declared FIRST: both validators below read it
    mongo_admin_url: SecretStr | None = None
    mongo_reader_password: SecretStr | None = None

    @field_validator("mongo_admin_url")
    @classmethod
    def _admin_url(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None:
            return None
        parsed = mongo_uri(value)
        if parsed["username"] in (None, MONGO_READER_USER):
            raise ValueError(f"must name an administrator, not {MONGO_READER_USER}")
        # Same rule as the reader password: the published compose root password only on a dev box.
        if parsed["password"] == PUBLISHED_DEV_MONGO_ROOT_PASSWORD and not info.data.get(
            "allow_dev_secrets"
        ):
            raise ValueError(
                "uses the published dev-only root password; choose another, or set "
                "FLEET_AGENT_ALLOW_DEV_SECRETS=true on a dev machine"
            )
        return value

    @field_validator("mongo_reader_password")
    @classmethod
    def _reader_password(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        return check_role_password(value, PUBLISHED_DEV_MONGO_READER_PASSWORD, info)
