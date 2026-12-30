"""Contract: the hash the worker builds from the valid event fixtures is a valid live.v1 read
model (read-models/live.v1.schema.json, through jsonschema, and the generated Pydantic model)."""

import asyncio
import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from worker_fakes import EXAMPLES, FakeStore, fixed_now, record

from robofleet_contracts.read_models.live_v1_schema import LiveRobotStateV1
from robofleet_telemetry_worker.record_processor import Outcome, RecordProcessor

SCHEMAS = EXAMPLES.parent / "schemas"


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def _validator() -> Draft202012Validator:
    resources = [
        (doc["$id"], Resource.from_contents(doc))
        for doc in (_read(p) for p in SCHEMAS.rglob("*.schema.json"))
    ]
    registry: Registry[Any] = Registry().with_resources(resources)
    schema = _read(SCHEMAS / "read-models" / "live.v1.schema.json")
    return Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())


def _apply(*fixtures: str) -> tuple[dict[str, str], list[Outcome]]:
    store = FakeStore()
    processor = RecordProcessor(store, clock=fixed_now)

    async def scenario() -> list[Outcome]:
        return [
            await processor.process(record((EXAMPLES / "valid" / name).read_bytes(), offset))
            for offset, name in enumerate(fixtures)
        ]

    outcomes = asyncio.run(scenario())
    return store.hashes["rbt-wh1-003"], outcomes


def _assert_valid_live_hash(state: dict[str, str]) -> None:
    errors = list(_validator().iter_errors(state))
    assert errors == [], [e.message for e in errors]
    LiveRobotStateV1.model_validate_json(json.dumps(state))
    assert all(value != "" for value in state.values())


@pytest.mark.parametrize(
    "fixtures",
    [
        ("robot.telemetry.received.json",),
        ("robot.telemetry.received--sensor-faults.json",),
        ("robot.heartbeat.received.json",),
        ("robot.heartbeat.received.json", "robot.telemetry.received.json"),
        ("robot.telemetry.received.json", "robot.telemetry.received--sensor-faults.json"),
    ],
    ids=lambda names: "+".join(n.removesuffix(".json") for n in names),
)
def test_hash_built_from_valid_fixtures_matches_live_v1(fixtures: tuple[str, ...]) -> None:
    state, outcomes = _apply(*fixtures)
    assert outcomes == [Outcome.APPLIED] * len(fixtures)
    _assert_valid_live_hash(state)


def test_sensor_fault_after_telemetry_removes_the_faulted_field() -> None:
    state, _ = _apply(
        "robot.telemetry.received.json", "robot.telemetry.received--sensor-faults.json"
    )
    assert "temperature_c" not in state
    assert state["last_sequence"] == "1843"
    _assert_valid_live_hash(state)


def test_heartbeat_fixture_is_stale_after_the_telemetry_fixture() -> None:
    # One shared per-robot counter: heartbeat 601 is older than telemetry 1842.
    state, outcomes = _apply("robot.telemetry.received.json", "robot.heartbeat.received.json")
    assert outcomes == [Outcome.APPLIED, Outcome.STALE]
    assert "connectivity" not in state
