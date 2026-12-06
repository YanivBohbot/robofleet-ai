"""Contract tests (ADR-0005): every golden fixture must behave the same in Python as in TypeScript.

Valid fixtures are accepted, and each invalid fixture is rejected. The raw JSON Schemas are the
source of truth, so this suite validates against them directly with `jsonschema`. Tests for the
generated Pydantic models come with codegen (P1-04).

Note: without an optional RFC 3339 checker installed, jsonschema's FormatChecker does not check
`format: date-time`. UTC timestamps are still enforced by the schema's `pattern`, and Ajv
(ajv-formats) checks the format on the TypeScript side.
"""

import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = ROOT / "schemas"
EXAMPLES = ROOT / "examples"


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _schema_files() -> list[Path]:
    return sorted([*SCHEMAS.glob("*.json"), *SCHEMAS.glob("events/*.json")])


@cache
def _registry() -> Registry[Any]:
    resources = []
    for path in _schema_files():
        doc = _read(path)
        resources.append((doc["$id"], Resource.from_contents(doc)))
    return Registry().with_resources(resources)


def _validator(event_type: str) -> Draft202012Validator:
    schema = _read(SCHEMAS / "events" / f"{event_type}.v1.schema.json")
    return Draft202012Validator(schema, registry=_registry(), format_checker=FormatChecker())


def _fixtures(kind: str) -> list[Path]:
    return sorted((EXAMPLES / kind).glob("*.json"))


def _event_type(fixture: Path) -> str:
    """Fixture names are `<event_type>.json` or `<event_type>--<case>.json`."""
    return fixture.stem.split("--")[0]


@pytest.mark.parametrize("schema_file", _schema_files(), ids=lambda p: p.name)
def test_schema_is_valid_draft_2020_12(schema_file: Path) -> None:
    Draft202012Validator.check_schema(_read(schema_file))


@pytest.mark.parametrize("fixture", _fixtures("valid"), ids=lambda p: p.name)
def test_valid_fixture_is_accepted(fixture: Path) -> None:
    errors = list(_validator(_event_type(fixture)).iter_errors(_read(fixture)))
    assert errors == [], [e.message for e in errors]


@pytest.mark.parametrize("fixture", _fixtures("invalid"), ids=lambda p: p.name)
def test_invalid_fixture_is_rejected(fixture: Path) -> None:
    errors = list(_validator(_event_type(fixture)).iter_errors(_read(fixture)))
    assert errors, f"{fixture.name} should be rejected but validated"


def test_both_fixture_sets_exist() -> None:
    assert _fixtures("valid")
    assert _fixtures("invalid")
