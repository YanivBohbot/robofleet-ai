"""Create or update the INSERT-only role of approved work orders: `fleet_agent_work_order_writer`.

The rights behind the agent's only write in PostgreSQL
(`agent/tools/maintenance/work_order_store.py`): log in, use the schema `fleet_agent`, INSERT in
`maintenance_work_order`. It cannot read, not even its own rows, nor change or delete anything.

Written like `reader_role.py` on purpose: it can run again, and sets the password again each time.
"""

from typing import Any

from psycopg import Connection, sql

from ...config.store_roles import WRITER_ROLE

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
