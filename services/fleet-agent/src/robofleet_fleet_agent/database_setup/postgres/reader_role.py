"""Create or update the read-only role the running service uses: `fleet_agent_reader`.

Its rights: log in, use the schema `fleet_agent`, SELECT on its two tables. Nothing on the backend's
schemas. Its sessions are read-only by default.

- It can run again: create the role if it is missing, then set its rights and its password again.
- The password is hashed here, before it is sent (`encrypt_password`), so the SQL text never holds
  it.
"""

from typing import Any

from psycopg import Connection, sql

from ...config.store_roles import READER_ROLE

SCHEMA = "fleet_agent"
TABLES = ("maintenance_event", "maintenance_work_order")
CONNECTION_LIMIT = 10


def ensure_reader_role(connection: Connection[Any], password: str) -> None:
    """Run in ONE transaction on the owner's connection. Never logs the password."""
    role = sql.Identifier(READER_ROLE)
    schema = sql.Identifier(SCHEMA)
    verifier = connection.pgconn.encrypt_password(
        password.encode("utf-8"), READER_ROLE.encode("ascii"), b"scram-sha-256"
    ).decode("ascii")
    statements = [
        # CREATE ROLE has no IF NOT EXISTS; the DO block makes it idempotent.
        sql.SQL(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = {name}) THEN "
            "CREATE ROLE {role} LOGIN; END IF; END $$"
        ).format(name=sql.Literal(READER_ROLE), role=role),
        sql.SQL(
            "ALTER ROLE {role} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
            "NOREPLICATION NOBYPASSRLS CONNECTION LIMIT {limit} PASSWORD {verifier}"
        ).format(
            role=role,
            limit=sql.Literal(CONNECTION_LIMIT),
            verifier=sql.Literal(verifier),
        ),
        sql.SQL("ALTER ROLE {role} SET default_transaction_read_only = on").format(role=role),
        sql.SQL("REVOKE ALL ON SCHEMA {schema} FROM {role}").format(schema=schema, role=role),
        sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {role}").format(
            schema=schema, role=role
        ),
        sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schema} FROM {role}").format(
            schema=schema, role=role
        ),
        sql.SQL("GRANT USAGE ON SCHEMA {schema} TO {role}").format(schema=schema, role=role),
        *(
            sql.SQL("GRANT SELECT ON {table} TO {role}").format(
                table=sql.Identifier(SCHEMA, table), role=role
            )
            for table in TABLES
        ),
    ]
    with connection.transaction():
        for statement in statements:
            connection.execute(statement)
