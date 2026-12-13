"""Argument checks shared by every tool: the robot id format, the same as the backend's.

Role in the architecture: the model chooses tool arguments, so they are untrusted input. Each
tool validates them here BEFORE any call to the backend, the database or Kafka. A bad value is
answered to the model as a data error; it never reaches a query or a URL.
"""

import re

# Same pattern as the backend (openapi RobotId) and the event contracts.
ROBOT_ID_PATTERN = re.compile(r"^rbt-[a-z0-9-]{1,40}$")


def normalize_robot_id(value: str) -> str | None:
    """The robot id in lower case, or None when it does not have the backend's format."""
    candidate = value.strip().lower()
    return candidate if ROBOT_ID_PATTERN.fullmatch(candidate) else None
