"""Starts the service: `uv run --env-file .env robofleet-fleet-agent`.

In order: JSON logs; refuse to start if a tracing service is configured
(`config/tracing_guard.py`); read the settings; listen on 127.0.0.1:`FLEET_AGENT_PORT`.

Exit codes: 0 on a clean stop (Ctrl+C), 2 when a setting is wrong or tracing is on.
"""

import os
import sys
import uuid

import uvicorn
from pydantic import ValidationError

from . import __version__
from .api.app import create_app
from .config.json_logs import configure_logging, get_logger, set_run_id
from .config.settings import FleetAgentSettings, describe_errors
from .config.tracing_guard import enabled_tracing_variables

PROG = "robofleet-fleet-agent"
EXIT_CONFIG = 2
LIMIT_CONCURRENCY = 32  # open connections; past it uvicorn answers a plain-text 503 itself

_log = get_logger("main")


def main() -> int:
    configure_logging()
    set_run_id(str(uuid.uuid4()))
    tracing = enabled_tracing_variables(os.environ)
    if tracing:
        _log.error(
            "refusing to start: tracing export is enabled; unset these variables",
            extra={"fields": {"variables": tracing}},
        )
        return EXIT_CONFIG
    os.environ["OTEL_SDK_DISABLED"] = "true"
    try:
        settings = FleetAgentSettings()
    except ValidationError as error:
        for line in describe_errors(error):
            print(f"{PROG}: error: {line}", file=sys.stderr)
        return EXIT_CONFIG
    _log.info(
        "fleet agent starting",
        extra={
            "fields": {
                "version": __version__,
                "host": settings.bind_host,
                "port": settings.port,
                "in_cluster": settings.in_cluster,
            }
        },
    )
    uvicorn.run(
        create_app(settings),
        # 127.0.0.1 (the dashboard's dev proxy), or 0.0.0.0 in the in-cluster mode only.
        host=settings.bind_host,
        port=settings.port,
        log_config=None,  # our JSON handler formats uvicorn's lines too
        access_log=False,  # the app logs one line per chat request, without the message
        server_header=False,
        limit_concurrency=LIMIT_CONCURRENCY,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
