"""The tracing refusal: which environment variables would send traces out of the process.

`main.py` refuses to start when one is set (it logs the names, never the values). Tracing would
ship prompts, robot data and answers to a destination nobody approved (CLAUDE.md).

- Strands creates spans through the OpenTelemetry API, so the OTel exporter variables count.
- `LANGFUSE_BASE_URL` counts too: strands has no Langfuse exporter, but reads that variable to
  shape its span attributes (strands 1.70.0, `strands/telemetry/tracer.py`, `Tracer.is_langfuse`).
"""

from collections.abc import Mapping

# Refused when set to a truthy value.
TRACING_FLAG_VARIABLES = (
    "LANGSMITH_TRACING",
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_TRACING",
)
# Any non-empty, non-falsy value of these means "export somewhere".
TRACING_DESTINATION_VARIABLES = (
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
    "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",
    "OTEL_TRACES_EXPORTER",
    "OTEL_METRICS_EXPORTER",
    "OTEL_LOGS_EXPORTER",
    "LANGFUSE_BASE_URL",
)
_FALSY = frozenset({"", "0", "false", "no", "off", "none"})


def enabled_tracing_variables(environ: Mapping[str, str]) -> list[str]:
    """The tracing variables that would send data out (names only, never values)."""
    flags = [
        name
        for name in TRACING_FLAG_VARIABLES
        if environ.get(name, "").strip().lower() not in _FALSY
    ]
    destinations = [
        name
        for name in TRACING_DESTINATION_VARIABLES
        if environ.get(name, "").strip().lower() not in _FALSY
    ]
    return flags + destinations
