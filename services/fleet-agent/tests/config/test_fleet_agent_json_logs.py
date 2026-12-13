"""JSON logs: one object per line, the correlation id, and no third-party arguments."""

import io
import json
import logging

from robofleet_fleet_agent.config.json_logs import (
    configure_logging,
    correlation_id_var,
    get_logger,
    set_run_id,
)


def test_a_line_is_json_with_the_request_correlation_id() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    set_run_id("run-1")
    token = correlation_id_var.set("req-1")
    try:
        get_logger("test").info("hello", extra={"fields": {"count": 2}})
    finally:
        correlation_id_var.reset(token)
    get_logger("test").info("outside")
    first, second = (json.loads(line) for line in stream.getvalue().splitlines())
    assert first["msg"] == "hello"
    assert first["count"] == 2
    assert first["correlation_id"] == "req-1"
    assert second["correlation_id"] == "run-1"


def test_third_party_arguments_are_dropped_and_tracebacks_never_written() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    logging.getLogger("strands.event_loop").error("exception=<%s> | failed", "SECRET-PAYLOAD")
    try:
        raise ValueError("SECRET-MESSAGE")
    except ValueError:
        logging.getLogger("botocore.x").warning("call failed", exc_info=True)
    text = stream.getvalue()
    assert "SECRET-PAYLOAD" not in text
    assert "SECRET-MESSAGE" not in text
    assert "Traceback" not in text
    assert json.loads(text.splitlines()[1])["error_class"] == "ValueError"


def test_third_party_debug_lines_are_not_written() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    logging.getLogger("strands.agent").debug("messages=<%s>", "user text")
    assert stream.getvalue() == ""


def test_an_unlisted_library_logs_through_the_root_as_filtered_json() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    configure_logging(stream=stream)  # idempotent: still one line per record
    logging.getLogger("httpx.unlisted").warning("request to <%s>", "SECRET-URL")
    lines = stream.getvalue().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["logger"] == "httpx.unlisted"
    assert "SECRET-URL" not in lines[0]


def test_other_root_handlers_are_left_alone() -> None:
    other = logging.NullHandler()
    root = logging.getLogger()
    root.addHandler(other)
    try:
        configure_logging(stream=io.StringIO())
        assert other in root.handlers
    finally:
        root.removeHandler(other)


def test_the_filter_never_changes_the_record_other_root_handlers_see() -> None:
    seen: list[str] = []

    class Recorder(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.getMessage())

    stream = io.StringIO()
    configure_logging(stream=stream)
    recorder = Recorder()
    root = logging.getLogger()
    root.addHandler(recorder)  # added after ours, so it runs after our filter
    try:
        logging.getLogger("httpx.other").warning("value=<%s>", "kept-for-others")
    finally:
        root.removeHandler(recorder)
    assert seen == ["value=<kept-for-others>"]
    assert "kept-for-others" not in stream.getvalue()
