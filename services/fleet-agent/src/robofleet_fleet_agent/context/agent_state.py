"""The agent's state: `FleetState`, what we remember about a user besides the messages.

Written by code only, from facts the backend or our own tool confirmed, never from the model's
text. `context/turn_context.py` turns it into a short hint for the model.

Strands concept: `agent.state`, a JSON key-value store that Strands never sends to the model and
that the session snapshot saves (strands 1.70.0, `strands/types/json_dict.py`). Our state is ONE
key, read by `load_state` and written by `save_state`; no other file touches `agent.state`.

- The defaults are in the schema, not in `Agent(state={...})`: a restored snapshot replaces the
  whole state, so a default given to the constructor would be lost.
- The snapshot is a file somebody can edit: every read is validated, and a malformed field falls
  back to its default without losing the others.
- The `remember_*` functions have no `await`, so no other tool of the turn can run between their
  read and their write.
- A hint, not a permission: our per-robot tools still ask the backend; the MongoDB tools never do.
"""

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    field_validator,
)
from strands.agent.state import AgentState
from strands.types.agent import LocalAgent

from ..tools.backend.records import ASCII_ID_PATTERN
from ..tools.validation import ROBOT_ID_PATTERN
from .request_context import Decision

STATE_KEY = "fleet"
MAX_RECENT_ROBOTS = 3

# `.pattern`: Pydantic's own engine then checks it, whose `$` does not accept a final newline.
RobotId = Annotated[str, Field(pattern=ROBOT_ID_PATTERN.pattern)]
SiteId = Annotated[str, Field(pattern=ASCII_ID_PATTERN.pattern)]


class LastDecision(BaseModel):
    """What `propose_maintenance` did with the last human decision (not its text: model text)."""

    model_config = ConfigDict(strict=True)

    robot_id: RobotId
    decision: Literal["approve", "reject"]
    work_order_created: bool


class FleetState(BaseModel):
    """Every field of the state. A new one only needs a type and a default."""

    model_config = ConfigDict(strict=True)

    recent_robot_ids: list[RobotId] = Field(default_factory=list, max_length=MAX_RECENT_ROBOTS)
    current_site_id: SiteId | None = None
    last_decision: LastDecision | None = None

    @field_validator("*", mode="wrap")
    @classmethod
    def _malformed_is_default(
        cls, value: Any, validate: ValidatorFunctionWrapHandler, info: ValidationInfo
    ) -> Any:
        try:
            return validate(value)
        except ValidationError:
            field = cls.model_fields[str(info.field_name)]
            return field.get_default(call_default_factory=True)


def load_state(agent: LocalAgent) -> FleetState:
    stored = agent.state.get(STATE_KEY)  # a copy: a change counts only after `save_state`
    return FleetState.model_validate(stored if isinstance(stored, dict) else {})


def save_state(agent: LocalAgent, state: FleetState) -> None:
    agent.state.set(STATE_KEY, state.model_dump())


def empty_broken_state(agent: LocalAgent) -> None:
    """After a restore: Strands accepts any JSON value as the state, but `get` needs an object."""
    if not isinstance(agent.state.get(), dict):
        agent.state = AgentState()


def remember_robot(agent: LocalAgent, robot_id: str) -> None:
    """Newest first. Call it only after the backend answered 200 for this ONE robot."""
    state = load_state(agent)
    others = [other for other in state.recent_robot_ids if other != robot_id]
    state.recent_robot_ids = [robot_id, *others][:MAX_RECENT_ROBOTS]
    save_state(agent, state)


def remember_site(agent: LocalAgent, site_id: object) -> None:
    """Call it only when the backend returned a robot OF this site.

    A 200 is not enough: a filter on an unknown site also answers 200, with no robot."""
    if isinstance(site_id, str) and ASCII_ID_PATTERN.fullmatch(site_id):
        state = load_state(agent)
        state.current_site_id = site_id
        save_state(agent, state)


def remember_decision(agent: LocalAgent, decided: Decision | None) -> None:
    """None when a new proposal starts: an older decision must not pass for its result."""
    state = load_state(agent)
    state.last_decision = None
    if decided is not None:
        state.last_decision = LastDecision(
            robot_id=decided.robot_id,
            decision=decided.decision,
            work_order_created=decided.work_order_created,
        )
    save_state(agent, state)
