"""The MongoDB prompt note stays in step with the collections' validators (no server, no model).

`collection-schema` gives the model the field types but not the allowed values, so `MCP_PROMPT_NOTE`
writes them down. These tests fail when `database_setup/mongodb/collections.py` changes
and the note does not.
"""

import re

import pytest

from robofleet_fleet_agent.agent.prompts.tool_notes import MCP_PROMPT_NOTE
from robofleet_fleet_agent.agent.tools.incident_notes.mongodb_tools import FILTER_FIELDS
from robofleet_fleet_agent.database_setup.mongodb.collections import (
    COLLECTIONS,
    INCIDENT_CATEGORIES,
    INCIDENT_SEVERITIES,
    SHIFTS,
    CollectionSpec,
)

NOT_CITED = {"_id", "demo_data"}  # of no use to answer a question


def _fields(spec: CollectionSpec) -> set[str]:
    return set(spec.validator["$jsonSchema"]["properties"])


def _line_about(spec: CollectionSpec) -> str:
    [line] = [text for text in MCP_PROMPT_NOTE.splitlines() if text.startswith(f"{spec.name}:")]
    return line


@pytest.mark.parametrize("spec", COLLECTIONS, ids=lambda spec: spec.name)
def test_the_note_lists_the_fields_of_each_collection(spec: CollectionSpec) -> None:
    words = set(re.findall(r"\w+", _line_about(spec)))
    assert _fields(spec) - NOT_CITED <= words


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("severity", INCIDENT_SEVERITIES),
        ("category", INCIDENT_CATEGORIES),
        ("shift", SHIFTS),
    ],
)
def test_the_note_gives_exactly_the_allowed_values(field: str, values: tuple[str, ...]) -> None:
    assert f"{field} ({', '.join(values)})" in MCP_PROMPT_NOTE


def test_the_filter_fields_are_real_fields() -> None:
    assert set(FILTER_FIELDS) <= {field for spec in COLLECTIONS for field in _fields(spec)}


def test_the_note_names_nothing_that_does_not_exist() -> None:
    """Catches a renamed field: every snake_case word of the note is a known name."""
    known = {"mongo_find", "mongo_count", "fleet_agent", *INCIDENT_CATEGORIES}
    for spec in COLLECTIONS:
        known |= {spec.name} | _fields(spec)
    assert set(re.findall(r"[a-z]+(?:_[a-z]+)+", MCP_PROMPT_NOTE)) <= known
