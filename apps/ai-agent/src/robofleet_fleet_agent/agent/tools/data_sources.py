"""The data sources of the tools: what each one offers, the records it returns, how it fails.

The tools know a source only by its description here (a `Protocol`). The code that really connects
is in the folder of each subject (`backend_client.py`, `kafka_reader.py`...); a test gives a fake.

- A source that fails raises the error written next to it. The text of an error never holds a
  token, a password or an answer.
- This file imports nothing from the package, so every tool can import it.
"""

import threading
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Protocol

# --- the backend: the state of the robots (`robots/`) -------------------------------------------


class FleetBackend(Protocol):
    """The four reads of the tools, each with the CALLER's token."""

    async def robot(
        self, *, token: str, correlation_id: str, robot_id: str
    ) -> dict[str, Any] | None: ...

    async def fleet_live(
        self, *, token: str, correlation_id: str, site_id: str | None
    ) -> dict[str, Any]: ...

    async def robot_live(
        self, *, token: str, correlation_id: str, robot_id: str
    ) -> dict[str, Any] | None: ...

    async def robots_page(
        self,
        *,
        token: str,
        correlation_id: str,
        site_id: str | None,
        model: str | None,
        cursor: str | None,
        limit: int,
    ) -> dict[str, Any]: ...


class BackendError(Exception):
    """Base class. Messages never carry the token or the response body."""


class BackendAuthError(BackendError):
    """The backend answered 401: the caller's token is missing, invalid or expired."""


class BackendForbiddenError(BackendError):
    """The backend answered 403: the token is valid, but its role may not read this resource.

    Deliberately NOT a `BackendAuthError`: a valid token must not be reported as a bad one. The API
    answers 403 when it happens on the token check; during a tool call the model is told "forbidden"
    (`agent/middleware/failed_tool_calls.py`) and the run goes on (it never stops the request the
    way a 401 or an outage does)."""


class BackendUnavailableError(BackendError):
    """No usable answer: an unexpected status, an unreadable body, or `BackendTransientError`."""


class BackendTransientError(BackendUnavailableError):
    """The backend did not answer (network error, timeout) or answered 5xx: it may recover.

    The only failure `agent/middleware/failed_tool_calls.py` tries again. The others (an unexpected
    status, an unreadable or oversized body) would most likely fail the same way."""


class BackendRejectedError(BackendError):
    """The backend answered 400: the parameters were refused (the model gets a data error)."""


# --- Kafka: the last minutes of a robot (`telemetry/`) ------------------------------------------


@dataclass(frozen=True)
class TelemetrySample:
    timestamp_ms: int  # Kafka record timestamp (producer wall clock), used to order the samples
    battery_percentage: float | None
    temperature_c: float | None
    operational_status: str | None


@dataclass(frozen=True)
class TelemetryWindow:
    samples: list[TelemetrySample]
    records_scanned: int
    invalid_records: int
    capped: bool  # True when a bound (records or time) cut the window short


class TelemetrySource(Protocol):
    async def read_window(self, robot_id: str, minutes: int) -> TelemetryWindow: ...


class TelemetryUnavailableError(Exception):
    """Kafka could not be reached or the topic is missing. Carries the error class only."""


# --- PostgreSQL: the maintenance records (`maintenance/`) ---------------------------------------


@dataclass(frozen=True)
class MaintenanceEvent:
    robot_id: str
    occurred_at: datetime
    kind: str
    summary: str
    performed_by: str
    demo_data: bool  # True for the fictional seed rows


class MaintenanceStore(Protocol):
    async def recent_events(self, robot_id: str, limit: int) -> list[MaintenanceEvent]: ...


class MaintenanceStoreUnavailableError(Exception):
    """The database could not be reached or the query failed. Carries the error class only."""


@dataclass(frozen=True)
class WorkOrder:
    robot_id: str
    summary: str
    priority: str  # low, medium or high
    proposed_by_sub_hash: str
    approved_by_sub_hash: str
    tool_use_id: str


class WorkOrderStore(Protocol):
    async def insert(self, order: WorkOrder) -> None: ...


class WorkOrderStoreUnavailableError(Exception):
    """The insert failed or could not be tried. Carries the error class only."""


# --- the MongoDB MCP server: the incident notes (`incident_notes/`) -----------------------------


class Recovery(Enum):
    """What `recover()` found, hence what to do with the failed call."""

    HEALTHY = "healthy"  # the server answers: the error is about the call itself
    RESTARTED = "restarted"  # a new process runs: call again
    DOWN = "down"  # no server for now


class RestartableServer(Protocol):
    restarts: int  # how many times it was restarted

    async def recover(self, seen_restarts: int, cancel_signal: threading.Event) -> Recovery: ...
