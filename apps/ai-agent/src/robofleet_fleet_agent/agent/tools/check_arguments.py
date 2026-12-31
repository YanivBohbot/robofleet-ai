"""Checks what the model sends to a tool, before any URL or query uses it.

A check returns the clean value, or raises `ToolError`: the tool stops there, and
`agent/middleware/failed_tool_calls.py` gives the message to the model, which can explain it.
"""

from ...config.id_formats import ASCII_ID_PATTERN, normalize_robot_id


class ToolError(Exception):
    """The tool cannot answer, and the model may be told why.

    The message is OUR fixed text, plus at most an id already checked: never what the model sent,
    never a text of the backend.
    """


def checked_robot_id(robot_id: str) -> str:
    """The robot id in lower case."""
    checked = normalize_robot_id(robot_id)
    if checked is None:
        raise ToolError("invalid robot_id format: expected an id like rbt-sim-amr-0003")
    return checked


def checked_optional_id(value: str | None, name: str) -> str | None:
    """The id without spaces around it, or None when it was not given."""
    if value is None or value.strip() == "":  # models sometimes send "" for "not given"
        return None
    value = value.strip()
    if ASCII_ID_PATTERN.fullmatch(value) is None:
        raise ToolError(f"invalid {name} format")
    return value
