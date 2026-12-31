"""The functions our tools call to change the agent's state, one per fact.

Each one loads the state, changes one thing and saves it (`fleet_state.py`). None of them waits, so
two tools that run at the same time cannot lose each other's change.

Strands concept: a tool reaches the state of its agent through `tool_context.agent`. When each fact
is written, and why: docs/memory.md.
"""

from datetime import UTC, datetime
from typing import Literal

from strands.types.agent import LocalAgent

from ...config.id_formats import ASCII_ID_PATTERN
from .fleet_state import (
    MAX_RECENT_ROBOTS,
    MAX_WATCHLIST_ROBOTS,
    LastDecision,
    Preferences,
    load_state,
    save_state,
)


def add_recent_robot(agent: LocalAgent, robot_id: str) -> None:
    """Call it when the backend answered 200 for this one robot."""
    state = load_state(agent)
    others = [other for other in state.recent_robot_ids if other != robot_id]
    state.recent_robot_ids = [robot_id, *others][:MAX_RECENT_ROBOTS]
    save_state(agent, state)


def set_current_site(agent: LocalAgent, site_id: object) -> None:
    """Call it when the backend returned a robot of this site. A malformed id is ignored."""
    if isinstance(site_id, str) and ASCII_ID_PATTERN.fullmatch(site_id):
        state = load_state(agent)
        state.current_site_id = site_id
        save_state(agent, state)


def set_watchlist(agent: LocalAgent, robot_ids: list[str]) -> None:
    """Call it with every robot of a new watchlist, in its order. An empty list empties it."""
    state = load_state(agent)
    state.watchlist_robot_ids = robot_ids[:MAX_WATCHLIST_ROBOTS]
    state.watchlist_is_cut = len(robot_ids) > MAX_WATCHLIST_ROBOTS
    save_state(agent, state)


def set_trend_minutes(agent: LocalAgent, minutes: int) -> None:
    """Call it when a telemetry trend was read, with its window."""
    state = load_state(agent)
    state.trend_minutes = minutes
    save_state(agent, state)


def utc_now() -> datetime:
    """The clock of `set_last_decision` (the tests replace it)."""
    return datetime.now(UTC)


def set_last_decision(
    agent: LocalAgent,
    *,
    robot_id: str,
    decision: Literal["approve", "reject"],
    work_order_created: bool,
) -> None:
    """Call it when `propose_maintenance` has applied a human decision."""
    state = load_state(agent)
    state.last_decision = LastDecision(
        robot_id=robot_id,
        decision=decision,
        work_order_created=work_order_created,
        decided_at=utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    save_state(agent, state)


def clear_last_decision(agent: LocalAgent) -> None:
    """Call it when a new proposal starts: the old decision must not pass for its result."""
    state = load_state(agent)
    state.last_decision = None
    save_state(agent, state)


def set_display_preferences(agent: LocalAgent, changes: dict[str, str]) -> Preferences:
    """Call it with only the preferences the user asked to change. Returns all of them."""
    state = load_state(agent)
    state.preferences = Preferences.model_validate(state.preferences.model_dump() | changes)
    save_state(agent, state)
    return state.preferences
