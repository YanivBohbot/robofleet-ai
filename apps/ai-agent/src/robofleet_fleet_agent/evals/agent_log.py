"""What the agent under test says about itself: its JSON log (its redirected stdout).

The runner trusts this log, not its own environment: which model and tools the agent really has,
where its memory is, and what each answer cost.
"""

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

NEEDED = {
    "llm_configured": "AWS credentials",
    "maintenance_history_configured": "FLEET_AGENT_DATABASE_URL",
    "maintenance_proposals_configured": "FLEET_AGENT_WORK_ORDER_DATABASE_URL",
}


def _lines(log: Path) -> Iterator[dict[str, Any]]:
    # utf-8-sig: PowerShell's `>` starts the file with a byte-order mark.
    for line in log.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


def read_configuration(log: Path) -> dict[str, Any]:
    """The "fleet agent ready" line of the agent's last start; empty when there is none."""
    ready = [entry for entry in _lines(log) if entry.get("msg") == "fleet agent ready"]
    return ready[-1] if ready else {}


def missing_from(configuration: Mapping[str, Any]) -> list[str]:
    """What the agent lacks to be the product people use: the cases need all of it."""
    missing = [name for flag, name in NEEDED.items() if not configuration.get(flag)]
    if "mongo_find" not in configuration.get("tools", []):
        missing.append("the MongoDB tools (FLEET_AGENT_MONGO_MCP_URL)")
    return missing


def read_usage(log: Path, correlation_id: str) -> dict[str, int] | None:
    """What one answer cost (zeros when the filter gave it); None when it is not in this log."""
    entries = [entry for entry in _lines(log) if entry.get("correlation_id") == correlation_id]
    for entry in entries:
        if entry.get("msg") == "chat stream request":
            # With prompt caching, Bedrock counts most of the input in the two cache fields.
            sent = ("input_tokens", "cache_read_tokens", "cache_write_tokens")
            return {
                "model_requests": sum(other.get("msg") == "model call" for other in entries),
                "input_tokens": sum(entry.get(field) or 0 for field in sent),
                "output_tokens": entry.get("output_tokens") or 0,
            }
    return None


def refusal_was_replaced(log: Path, correlation_id: str) -> bool:
    """The model refused, but promised the action: the user got the fixed refusal instead."""
    return any(
        entry.get("refusal_replaced") is True and entry.get("correlation_id") == correlation_id
        for entry in _lines(log)
    )
