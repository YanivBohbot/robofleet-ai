"""Structured JSON logs on stderr, one object per line, each with `correlation_id`.

While a record is processed, `correlation_id` is the event's own (validated) correlation id, so one
id ties the simulator run, the Kafka record and the worker's log lines together. Outside a record
it is the worker's run id, set once at startup with `set_run_id`. The run id is a process-wide
fallback, not only a context value: AIOConsumer runs the rebalance callbacks in tasks created from
its executor threads, which do not inherit the main task's context. Standard library only.
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import IO, Any

LOGGER_NAME = "robofleet_telemetry_worker"

correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)
_run_id: str | None = None


def set_run_id(run_id: str) -> None:
    """The correlation id of log lines written outside a record (process-wide)."""
    global _run_id
    _run_id = run_id


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


class JsonFormatter(logging.Formatter):
    """One JSON object per line. Extra context goes in `extra={"fields": {...}}`."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
            "correlation_id": correlation_id_var.get() or _run_id,
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            entry.update(fields)
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


def configure_logging(stream: IO[str] | None = None, level: int = logging.INFO) -> None:
    """Attach one JSON handler to the worker's logger tree (idempotent; root is untouched)."""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
