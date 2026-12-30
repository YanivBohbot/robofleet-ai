"""The database roles and users of the fleet agent's own stores, by name.

The setup commands (`database_setup/`) create them; the settings refuse a runtime URL that logs in
as anyone else; the SQL stores check them again at connect time. One name, one place, so the three
can never disagree.
"""

# PostgreSQL schema `fleet_agent`: USAGE on the schema and SELECT on its tables, nothing else
# (`database_setup/postgres/reader_role.py`). The runtime `FLEET_AGENT_DATABASE_URL` must name it.
READER_ROLE = "fleet_agent_reader"
# INSERT into the work-order table only (ADR-0020, `database_setup/postgres/writer_role.py`). The
# `FLEET_AGENT_WORK_ORDER_DATABASE_URL` must name it.
WRITER_ROLE = "fleet_agent_work_order_writer"
# MongoDB (ADR-0019): role `read` on the `fleet_agent` database only
# (`database_setup/mongodb/setup_mongodb.py`). The MCP URL must name it.
MONGO_READER_USER = "fleet_agent_mcp_reader"
MONGO_DATABASE = "fleet_agent"
