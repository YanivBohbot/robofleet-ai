"""Structured JSON logs on stderr, one object per line, each with a `correlation_id`.

Role in the architecture: every module logs through `get_logger(...)`; this file decides the
format. While a chat request runs, `correlation_id` is the request's id (also sent to the backend,
so one id ties the dashboard, this service and the backend together). Outside a request it is the
process run id set once by `main.py`.

Never logged: the bearer token, AWS credentials, the database URL, the user's message, the
answer, tool arguments or tool payloads. Tracebacks and exception messages are never written
either (they can echo request data): only the exception class name.
"""

import copy
import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import IO, Any

LOGGER_NAME = "robofleet_fleet_agent"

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
        if record.exc_info and record.exc_info[0] is not None:
            entry.setdefault("error_class", record.exc_info[0].__name__)
        return json.dumps(entry, default=str, ensure_ascii=False)


class _ThirdPartyArgsFilter(logging.Filter):
    """Drop the %-arguments of third-party log lines; keep only their static message template.

    Strands formats lines like "exception=<%s> | event loop cycle failed", and botocore or aiokafka
    lines can carry request details. The arguments may hold model, tool or request text, so only
    the template is written. This service's and uvicorn's own lines are left alone.
    """

    def filter(self, record: logging.LogRecord) -> bool | logging.LogRecord:
        if record.name.startswith((LOGGER_NAME, "uvicorn")):
            return True
        # A COPY: the same record also reaches the root logger's other handlers (pytest's
        # capture, for example), which must still see it unchanged. Python 3.12's
        # `Handler.handle` emits the record a filter returns (`logging/__init__.py`).
        cleaned = copy.copy(record)
        cleaned.args = None
        return cleaned


class _ServiceJsonHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Marks the handler this module installs, so a second call replaces only its own handler."""


def configure_logging(stream: IO[str] | None = None, level: int = logging.INFO) -> None:
    """Attach one JSON handler to this service's, uvicorn's and the libraries' loggers, and to
    the ROOT logger, so a library not listed here (httpx, mcp, boto3, urllib3...) is also
    written as filtered JSON instead of Python's plain last-resort output.

    Idempotent. Third-party libraries log at WARNING and above only, never their debug payloads.
    On the root logger only this module's previous handler is replaced: handlers others attached
    there (pytest's log capture, for example) are left alone.
    """
    handler = _ServiceJsonHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(_ThirdPartyArgsFilter())
    for name in (LOGGER_NAME, "uvicorn", "strands", "aiokafka", "botocore", "psycopg"):
        logger = logging.getLogger(name)
        for existing in list(logger.handlers):
            logger.removeHandler(existing)
        logger.addHandler(handler)
        logger.propagate = False
        logger.setLevel(level if name in (LOGGER_NAME, "uvicorn") else logging.WARNING)
    root = logging.getLogger()
    for existing in list(root.handlers):
        if isinstance(existing, _ServiceJsonHandler):
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(logging.WARNING)
