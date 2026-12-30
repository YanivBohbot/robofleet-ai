"""The format of the ids of robots and sites, the same as the backend's.

An id reaches this service from the model, from the backend or from a saved file: untrusted input
in the three cases. It is checked here BEFORE it goes into a URL, a query or the model's text.
"""

import re

# Same pattern as the backend (openapi RobotId) and the event contracts.
ROBOT_ID_PATTERN = re.compile(r"^rbt-[a-z0-9-]{1,40}$")
# openapi SiteId / RobotModel.
ASCII_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def normalize_robot_id(value: str) -> str | None:
    """The robot id in lower case, or None when it does not have the backend's format."""
    candidate = value.strip().lower()
    return candidate if ROBOT_ID_PATTERN.fullmatch(candidate) else None
