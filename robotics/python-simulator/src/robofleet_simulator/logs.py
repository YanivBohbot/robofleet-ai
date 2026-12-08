"""Structured JSON logs on stderr (stdout carries the events in stdout mode).

Every line carries `correlation_id`: the run's correlation id, the same one the events and the
registration requests carry, so one id ties HTTP calls, Kafka records and logs together. The
standard library is enough here: one formatter, no extra dependency.
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import IO, Any

LOGGER_NAME = "robofleet_simulator"

correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


class JsonFormatter(logging.Formatter):
    """One JSON object per line. Extra context goes in `extra={"fields": {...}}`."""

    def format(self, record: logging.LogRecord) -> str:
        # Log timestamps are wall-clock on purpose: they describe the process, not the simulation.
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
            "correlation_id": correlation_id_var.get(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            entry.update(fields)
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


def configure_logging(stream: IO[str] | None = None, level: int = logging.INFO) -> None:
    """Attach one JSON handler to the simulator's logger tree (idempotent; root is untouched)."""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
