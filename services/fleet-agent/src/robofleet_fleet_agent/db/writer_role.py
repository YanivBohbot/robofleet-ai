"""Create or update the INSERT-only login role of approved work orders (ADR-0020).

The role is `fleet_agent_work_order_writer`.

Role in the architecture: least privilege for the only write the agent does (ADR-0020). After a
human approved a maintenance proposal, `tools/sql/work_order_store.py` connects with
`FLEET_AGENT_WORK_ORDER_DATABASE_URL` as this role. Its rights, and nothing else:
- LOGIN, no superuser, no role or database creation, no replication, no RLS bypass;
- `USAGE` on schema `fleet_agent` and `INSERT` on `fleet_agent.maintenance_work_order`.
So it cannot SELECT (not even its own rows), UPDATE or DELETE, and it cannot touch the other
table or the backend's schemas (checked by the integration test, not yet run: Docker was off on
2026-12-15). No sequence grant: the `id` identity column is EXPECTED to need only INSERT; the
same test checks it.

Same shape as `db/reader_role.py` on purpose (one file per role, read side by side): idempotent
(create if missing, then ALTER, REVOKE ALL, the two GRANTs), the password set again on each run
(re-running rotates it), and hashed on the client (`PGconn.encrypt_password`), so the SQL text
carries only the SCRAM verifier.
"""

from typing import Any

from psycopg import Connection, sql

from ..config.settings import WRITER_ROLE

SCHEMA = "fleet_agent"
TABLE = "maintenance_work_order"
CONNECTION_LIMIT = 5


def ensure_writer_role(connection: Connection[Any], password: str) -> None:
    """Run in ONE transaction on the owner's connection. Never logs the password."""
    role = sql.Identifier(WRITER_ROLE)
    schema = sql.Identifier(SCHEMA)
    table = sql.Identifier(SCHEMA, TABLE)
    verifier = connection.pgconn.encrypt_password(
        password.encode("utf-8"), WRITER_ROLE.encode("ascii"), b"scram-sha-256"
    ).decode("ascii")
    statements = [
        sql.SQL(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = {name}) THEN "
            "CREATE ROLE {role} LOGIN; END IF; END $$"
        ).format(name=sql.Literal(WRITER_ROLE), role=role),
        sql.SQL(
            "ALTER ROLE {role} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
            "NOREPLICATION NOBYPASSRLS CONNECTION LIMIT {limit} PASSWORD {verifier}"
        ).format(role=role, limit=sql.Literal(CONNECTION_LIMIT), verifier=sql.Literal(verifier)),
        sql.SQL("REVOKE ALL ON SCHEMA {schema} FROM {role}").format(schema=schema, role=role),
        sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {role}").format(
            schema=schema, role=role
        ),
        sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schema} FROM {role}").format(
            schema=schema, role=role
        ),
        sql.SQL("GRANT USAGE ON SCHEMA {schema} TO {role}").format(schema=schema, role=role),
        sql.SQL("GRANT INSERT ON {table} TO {role}").format(table=table, role=role),
    ]
    with connection.transaction():
        for statement in statements:
            connection.execute(statement)
