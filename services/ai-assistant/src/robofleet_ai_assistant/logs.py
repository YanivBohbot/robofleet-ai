"""Structured JSON logs on stderr, one object per line, each with `correlation_id`.

Same approach as the telemetry worker: while a request is handled, `correlation_id` is the
request's own id (the `X-Correlation-Id` the caller sent, when it is a UUID, or a new one); it is
also sent to the backend, so one id ties the dashboard, the assistant and the backend lines
together. Outside a request it is the process run id, set once at startup with `set_run_id`.

Never log the bearer token, the OpenAI key, the user's message or the full answer: log tool
names, durations, outcomes and error classes (never tracebacks). Standard library only.
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import IO, Any

LOGGER_NAME = "robofleet_ai_assistant"

correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)
_run_id: str | None = None


def set_run_id(run_id: str) -> None:
    """The correlation id of log lines written outside a request (process-wide)."""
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
        # Never a traceback or an exception message: either can carry request data (an OpenAI
        # or pydantic error may echo the input). The class name is enough to find the code path;
        # the correlation id ties the line to the request. This also covers uvicorn's own
        # "Exception in ASGI application" lines, which go through this formatter.
        if record.exc_info and record.exc_info[0] is not None:
            entry.setdefault("error_class", record.exc_info[0].__name__)
        return json.dumps(entry, default=str, ensure_ascii=False)


def configure_logging(stream: IO[str] | None = None, level: int = logging.INFO) -> None:
    """Attach one JSON handler to the service's and uvicorn's logger trees (idempotent).

    uvicorn runs with `log_config=None` and no access log (see `__main__`), so its own lines
    (startup, errors) go through this formatter too. The root logger is untouched.
    """
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter())
    for name in (LOGGER_NAME, "uvicorn"):
        logger = logging.getLogger(name)
        for existing in list(logger.handlers):
            logger.removeHandler(existing)
        logger.addHandler(handler)
        logger.setLevel(level)
        logger.propagate = False
