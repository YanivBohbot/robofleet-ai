"""Create or update the read-only login role the running agent uses: `fleet_agent_reader`.

Least privilege for the SQL tool, called by `apply.py` after the migrations: LOGIN only (no
superuser, role or database creation, replication or RLS bypass), `USAGE` on schema
`fleet_agent`, `SELECT` on its two tables, and `default_transaction_read_only = on` as a second
default. No grant on the backend's schemas (`identity`, `fleet`) (proved by the integration test).

- Idempotent: create if missing, then ALTER, REVOKE ALL, GRANT; the password is set again on each
  run, so re-running rotates it.
- The password is hashed on the CLIENT (`PGconn.encrypt_password`, libpq's
  `PQencryptPasswordConn`, psycopg 3.3.10), so SQL text carries only the SCRAM verifier.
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
