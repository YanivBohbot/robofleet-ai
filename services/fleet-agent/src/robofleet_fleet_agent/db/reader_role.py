"""Create or update the read-only login role the running agent uses: `fleet_agent_reader`.

Role in the architecture: least privilege for the SQL tool. `db/apply.py` runs as the schema owner
(`FLEET_AGENT_DB_ADMIN_URL`) and calls `ensure_reader_role` after the migrations; the service then
connects with `FLEET_AGENT_DATABASE_URL` as this role. Its rights, and nothing else:
- LOGIN, no superuser, no role or database creation, no replication, no RLS bypass;
- `USAGE` on schema `fleet_agent` and `SELECT` on `fleet_agent.maintenance_event` and
  `fleet_agent.maintenance_work_order` (the approved work orders, ADR-0020: the reader may show
  them, only `fleet_agent_work_order_writer` adds them);
- `default_transaction_read_only = on` as a second, role-level default (the privileges are the real
  boundary: the role has no INSERT/UPDATE/DELETE, so turning the default off writes nothing).
It gets no grant on the backend's schemas (`identity`, `fleet`): PostgreSQL gives PUBLIC no
`USAGE` on a schema it did not create, so they stay unreadable (proved by the integration test).

Idempotent: every run converges to the same state (create if missing, then ALTER, REVOKE ALL and
the GRANTs), and sets the password again, so changing `FLEET_AGENT_DB_READER_PASSWORD` and
re-running the command rotates it.

The password is hashed on the CLIENT with libpq's `PQencryptPasswordConn` (psycopg 3.3.10
`PGconn.encrypt_password`, checked in `psycopg/pq/abc.py`, available in the binary
implementation). The SQL text therefore carries only the SCRAM verifier, never the plaintext, so a
server statement log cannot leak it. Identifiers and the verifier are composed with `psycopg.sql`.
"""

from typing import Any

from psycopg import Connection, sql

from ..config.settings import READER_ROLE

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
