"""Contract tests (ADR-0005): every golden fixture must behave the same in Python as in TypeScript.

Valid fixtures are accepted and each invalid fixture is rejected, twice over:
1. by the raw JSON Schemas (the source of truth), through `jsonschema`;
2. by the generated Pydantic models in gen/python, which is what Python services use at runtime.

Note: without an optional RFC 3339 checker installed, jsonschema's FormatChecker does not check
`format: date-time`. The Timestamp `pattern` is therefore the cross-language check, and every
malformed-date fixture must be one the pattern rejects. Ajv (ajv-formats) also checks calendar
validity on the TypeScript side.

Known divergence (documented in the package README): Pydantic accepts an explicit `null` for an
optional field that the schema does not mark nullable. No fixture relies on it.
"""

import importlib
import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import BaseModel, ValidationError
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = ROOT / "schemas"
EXAMPLES = ROOT / "examples"

# Fixture folder -> schema folder. Fixture names are `<name>.json` or `<name>--<case>.json`.
# `<name>` picks `<schema folder>/<name>.v1.schema.json`, or `<name>.schema.json` when the name
# already carries the version (read models).
GROUPS = {
    EXAMPLES: SCHEMAS / "events",
    EXAMPLES / "read-models": SCHEMAS / "read-models",
    EXAMPLES / "robot-channel": SCHEMAS / "robot-channel",
}


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _schema_files() -> list[Path]:
    return sorted(
        path
        for pattern in ("*", "events/*", "read-models/*", "robot-channel/*")
        for path in SCHEMAS.glob(f"{pattern}.json")
    )


@cache
def _registry() -> Registry[Any]:
    resources = []
    for path in _schema_files():
        doc = _read(path)
        resources.append((doc["$id"], Resource.from_contents(doc)))
    return Registry().with_resources(resources)


def _schema_path(fixture: Path) -> Path:
    name = fixture.stem.split("--")[0]
    folder = GROUPS[fixture.parent.parent]
    path = folder / f"{name}.schema.json"
    if not path.exists():
        path = folder / f"{name}.v1.schema.json"
    return path


def _validator(fixture: Path) -> Draft202012Validator:
    schema = _read(_schema_path(fixture))
    return Draft202012Validator(schema, registry=_registry(), format_checker=FormatChecker())


def _model(fixture: Path) -> type[BaseModel]:
    """The generated Pydantic class for a fixture: module from the schema path, class from title."""
    schema_path = _schema_path(fixture)
    group = schema_path.parent.name.replace("-", "_")
    module_name = schema_path.name.removesuffix(".json").replace(".", "_")
    module = importlib.import_module(f"robofleet_contracts.{group}.{module_name}")
    model = getattr(module, _read(schema_path)["title"])
    assert isinstance(model, type)
    assert issubclass(model, BaseModel)
    return model


def _fixtures(kind: str) -> list[Path]:
    return sorted(path for folder in GROUPS for path in (folder / kind).glob("*.json"))


def _id(path: Path) -> str:
    return path.relative_to(EXAMPLES).as_posix()


@pytest.mark.parametrize("schema_file", _schema_files(), ids=lambda p: p.name)
def test_schema_is_valid_draft_2020_12(schema_file: Path) -> None:
    Draft202012Validator.check_schema(_read(schema_file))


@pytest.mark.parametrize("fixture", _fixtures("valid"), ids=_id)
def test_valid_fixture_is_accepted(fixture: Path) -> None:
    errors = list(_validator(fixture).iter_errors(_read(fixture)))
    assert errors == [], [e.message for e in errors]


@pytest.mark.parametrize("fixture", _fixtures("invalid"), ids=_id)
def test_invalid_fixture_is_rejected(fixture: Path) -> None:
    errors = list(_validator(fixture).iter_errors(_read(fixture)))
    assert errors, f"{fixture.name} should be rejected but validated"


@pytest.mark.parametrize("fixture", _fixtures("valid"), ids=_id)
def test_generated_model_accepts_valid_fixture(fixture: Path) -> None:
    # Services receive bytes from Kafka or Redis, so validate from JSON text like they will.
    _model(fixture).model_validate_json(fixture.read_text(encoding="utf-8"))


@pytest.mark.parametrize("fixture", _fixtures("invalid"), ids=_id)
def test_generated_model_rejects_invalid_fixture(fixture: Path) -> None:
    with pytest.raises(ValidationError):
        _model(fixture).model_validate_json(fixture.read_text(encoding="utf-8"))


def test_both_fixture_sets_exist() -> None:
    assert _fixtures("valid")
    assert _fixtures("invalid")
