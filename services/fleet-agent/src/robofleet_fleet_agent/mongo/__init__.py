"""The fleet agent's MongoDB document store (ADR-0019): collections, demo seed, read-only user.

Only `mongo/apply.py` (the `robofleet-fleet-agent-mongo-db` command) writes it. The running agent
reads it through the official MongoDB MCP server (`tools/mcp/`), logged in as a read-only user.
"""
