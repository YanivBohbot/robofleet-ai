"""Untrusted-input limits of RecordProcessor.prepare (security review of Phase 2 step H2):
- a record value above TELEMETRY_MAX_RECORD_BYTES is invalid before any JSON parsing;
- a history document BSON cannot encode, or larger than the same cap, is THIS record's fault
  (invalid, skipped), never a whole-batch StoreFatalError in the insert.
"""

import asyncio
import io
import json
import logging
from typing import Any

import bson
import pytest
from worker_fakes import FakeStore, fixed_now, record, telemetry_event

from robofleet_telemetry_worker import record_processor
from robofleet_telemetry_worker.logs import configure_logging
from robofleet_telemetry_worker.record_processor import (
    DEFAULT_MAX_RECORD_BYTES,
    Outcome,
    RecordProcessor,
)

HUGE_INTEGER = b"1000000000000000000000000000000"  # 1e30, far beyond a 64-bit integer


def _prepare(value: bytes, max_record_bytes: int = DEFAULT_MAX_RECORD_BYTES) -> Any:
    processor = RecordProcessor(FakeStore(), clock=fixed_now, max_record_bytes=max_record_bytes)
    return processor.prepare(record(value, offset=7))


def _invalid_logs(stream: io.StringIO) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    return [line for line in lines if line["msg"] == "invalid record"]


def test_the_default_cap_is_64_kib() -> None:
    assert DEFAULT_MAX_RECORD_BYTES == 65_536


def test_a_record_above_the_cap_is_invalid_and_logged_by_size_only() -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.DEBUG)
    secret = "s" * 3000
    raw = telemetry_event(sensor_faults=[secret])

    prepared = _prepare(raw, max_record_bytes=2048)

    assert prepared.outcome is Outcome.INVALID
    assert prepared.document is None
    assert secret not in stream.getvalue()
    [entry] = _invalid_logs(stream)
    assert entry["offset"] == 7
    assert entry["error"] == f"record value of {len(raw)} bytes exceeds the 2048-byte limit"


def test_a_record_above_the_cap_is_rejected_before_json_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_parsing(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("parsed a record above the size cap")

    monkeypatch.setattr("robofleet_telemetry_worker.record_processor.json.loads", no_parsing)
    assert _prepare(b"{" + b" " * 70_000 + b"}").outcome is Outcome.INVALID


def test_a_record_at_the_cap_is_accepted() -> None:
    raw = telemetry_event()
    prepared = _prepare(raw, max_record_bytes=max(len(raw), 1024))
    assert prepared.outcome is None
    assert prepared.document is not None


@pytest.mark.parametrize(
    "field",
    [
        b'"x_m":12.4',  # pose.x_m
        b'"temperature_c":41.2',  # the body temperature
        b'"voltage_v":25.1',  # battery.voltage_v
    ],
)
def test_a_huge_json_integer_in_a_float_field_becomes_a_float_and_encodes(field: bytes) -> None:
    # Measured (pydantic 2.14, JSON mode): StrictFloat accepts a JSON integer and converts it, so
    # 10**30 arrives as the float 1e30, which BSON stores as a double. No crash, no overflow.
    raw = telemetry_event()
    assert field in raw, field
    name = field.split(b":")[0]
    mutated = raw.replace(field, name + b":" + HUGE_INTEGER)

    prepared = _prepare(mutated)

    assert prepared.outcome is None
    assert prepared.document is not None
    value = {
        b'"x_m"': prepared.document["x_m"],
        b'"temperature_c"': prepared.document["temperature_c"],
        b'"voltage_v"': prepared.document["battery_voltage_v"],
    }[name]
    assert isinstance(value, float)
    assert value == 1e30
    bson.encode(prepared.document)  # the insert can encode it


def test_a_huge_json_integer_in_a_motor_temperature_becomes_a_float_too() -> None:
    raw = telemetry_event().replace(b'"temperature_c":38.0', b'"temperature_c":' + HUGE_INTEGER)
    assert HUGE_INTEGER in raw
    prepared = _prepare(raw)
    assert prepared.outcome is None
    assert prepared.document is not None
    assert prepared.document["motors"][0]["temperature_c"] == 1e30
    bson.encode(prepared.document)


def test_a_float_beyond_the_double_range_is_invalid() -> None:
    # 1e400 overflows to inf in the JSON parser: the non-finite check makes the record invalid.
    raw = telemetry_event().replace(b'"x_m":12.4', b'"x_m":1e400')
    assert _prepare(raw).outcome is Outcome.INVALID


@pytest.mark.parametrize("depth", [50, 200, 1000, 2000, 5000])
@pytest.mark.parametrize(("opening", "closing"), [(b"[", b"]"), (b'{"a":', b"}")])
def test_a_nested_extra_field_is_accepted_or_invalid_never_a_crash(
    opening: bytes, closing: bytes, depth: int
) -> None:
    # The depth each parser refuses depends on the platform, so only the extremes are pinned.
    nested = opening * depth + b"1" + closing * depth
    raw = telemetry_event()[:-1] + b',"extra":' + nested + b"}"

    outcome = _prepare(raw).outcome

    if depth == 50:
        assert outcome is None
    elif depth >= 1000:
        assert outcome is Outcome.INVALID
    else:
        assert outcome in (None, Outcome.INVALID)


@pytest.mark.parametrize(
    "field", [b'"sequence":1', b'"boot_epoch":2', b'"x_m":12.4', b'"percentage":76.5']
)
def test_a_5000_digit_number_is_invalid_not_a_crash(field: bytes) -> None:
    raw = telemetry_event(sequence=1, boot_epoch=2)
    assert field in raw
    name = field.split(b":")[0]
    assert _prepare(raw.replace(field, name + b":" + b"9" * 5000)).outcome is Outcome.INVALID


def test_a_sequence_beyond_int64_is_invalid_not_a_crash() -> None:
    raw = telemetry_event(sequence=2**70)
    assert _prepare(raw).outcome is Outcome.INVALID


@pytest.mark.parametrize(
    ("document", "error_type"),
    [
        ({"x": 2**64}, "OverflowError"),  # an integer BSON cannot store
        ({"x": "\ud800"}, "UnicodeEncodeError"),  # a lone surrogate (not valid UTF-8)
        ({"x": object()}, "InvalidDocument"),  # a type BSON cannot encode
    ],
)
def test_a_document_bson_cannot_encode_is_invalid_and_logged_by_class_only(
    monkeypatch: pytest.MonkeyPatch, document: dict[str, Any], error_type: str
) -> None:
    # The contract and history_document already exclude these (Pydantic's JSON parser refuses a
    # lone surrogate; the sequence is checked): this is the safety net if one ever gets through.
    stream = io.StringIO()
    configure_logging(stream, level=logging.DEBUG)
    monkeypatch.setattr(record_processor, "history_document", lambda _event, _now: document)

    prepared = _prepare(telemetry_event())

    assert prepared.outcome is Outcome.INVALID
    [entry] = _invalid_logs(stream)
    assert entry["error"] == f"history document not encodable: {error_type}"


def test_an_encoded_document_above_the_cap_is_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = io.StringIO()
    configure_logging(stream, level=logging.DEBUG)
    big = {"x": "a" * 5000}
    monkeypatch.setattr(record_processor, "history_document", lambda _event, _now: big)

    prepared = _prepare(telemetry_event(), max_record_bytes=4096)

    assert prepared.outcome is Outcome.INVALID
    [entry] = _invalid_logs(stream)
    assert entry["error"] == "history document too large"
    assert entry["size_bytes"] == len(bson.encode(big))
    assert entry["max_bytes"] == 4096
    assert "a" * 100 not in stream.getvalue()


def test_an_invalid_record_never_reaches_the_live_store() -> None:
    store = FakeStore()
    processor = RecordProcessor(store, clock=fixed_now, max_record_bytes=1024)
    outcome = asyncio.run(processor.process(record(b"{" + b" " * 2000 + b"}", offset=0)))
    assert outcome is Outcome.INVALID
    assert store.calls == 0
