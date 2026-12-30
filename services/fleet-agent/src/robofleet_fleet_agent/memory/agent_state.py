"""The agent's state: a few facts and settings about one user, for example

    {"recent_robot_ids": ["rbt-sim-amr-0005"], "current_site_id": "warehouse-1",
     "trend_minutes": 10, "preferences": {"answer_length": "short", "language": "auto"}, ...}

- Who writes it: our tools, with the functions at the end of this file. Never the model's text.
- Who saves it: `conversation_memory.py`, one file per user, together with the messages.
- Who shows it to the model: `agent/turn_context.py` (hints) and
  `agent/display_preferences.py`.

Strands concept: `agent.state`, a small key-value store that the model does not see (strands
1.70.0, `strands/types/json_dict.py`). The reasons behind the choices: ARCHITECTURE.md 4.13.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationError
from strands.types.agent import LocalAgent

from ..config.id_formats import ASCII_ID_PATTERN, ROBOT_ID_PATTERN

STATE_KEY = "fleet"  # everything is stored under this one key of `agent.state`
MAX_RECENT_ROBOTS = 3
MAX_WATCHLIST_ROBOTS = 5

RobotId = Annotated[str, Field(pattern=ROBOT_ID_PATTERN.pattern)]


class LastDecision(BaseModel):
    """The last decision on a maintenance proposal: four answers about the same event."""

    robot_id: RobotId
    decision: Literal["approve", "reject"]
    work_order_created: bool
    decided_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")  # UTC


class Preferences(BaseModel):
    """How the user wants the answers displayed: what `set_user_preference` may change."""

    answer_length: Literal["short", "normal", "detailed"] = "normal"
    language: Literal["auto", "fr", "en"] = "auto"  # auto: the language of each question


class FleetState(BaseModel):
    """The whole state. To add a field: give it a type and a default."""

    # The last robots looked up one by one, newest first.
    recent_robot_ids: list[RobotId] = Field(default=[], max_length=MAX_RECENT_ROBOTS)
    # The last site the backend returned a robot of.
    current_site_id: str | None = Field(default=None, pattern=ASCII_ID_PATTERN.pattern)
    # The last maintenance watchlist, critical first. `is_cut`: it had more robots than we keep.
    watchlist_robot_ids: list[RobotId] = Field(default=[], max_length=MAX_WATCHLIST_ROBOTS)
    watchlist_is_cut: bool = False
    # The window of the last telemetry trend that was read (the limits of `get_telemetry_trend`).
    trend_minutes: int | None = Field(default=None, ge=1, le=15)
    # None: no decision yet, or a newer proposal was made.
    last_decision: LastDecision | None = None
    # The display the user asked for.
    preferences: Preferences = Preferences()


def load_state(agent: LocalAgent) -> FleetState:
    """Call it to read the state. Nothing saved yet, or not valid: an empty state."""
    try:
        return FleetState.model_validate(agent.state.get(STATE_KEY) or {})
    except ValidationError:
        return FleetState()


def save_state(agent: LocalAgent, state: FleetState) -> None:
    """Call it after a change: `load_state` returns a copy."""
    agent.state.set(STATE_KEY, state.model_dump())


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
