"""Entry point: `robofleet-ai-assistant` (or `python -m robofleet_ai_assistant`).

    uv run --env-file .env robofleet-ai-assistant

Serves the assistant API on 127.0.0.1:`ASSISTANT_PORT` (default 8100), never on another
interface. Logs are JSON lines on stderr. Exit codes: 0 on a clean stop (Ctrl+C), 2 on a
configuration error (the message names the variable, never its value), including LangSmith
tracing being switched on (LANGSMITH_TRACING, LANGCHAIN_TRACING_V2, ...). A missing
OPENAI_API_KEY is not an error: /health works and chat answers 503.
"""

import os
import sys
import uuid

import uvicorn
from pydantic import ValidationError

from . import __version__
from .api import create_app
from .config import AssistantSettings, describe_errors, enabled_tracing_variables
from .logs import configure_logging, get_logger, set_run_id

_PROG = "robofleet-ai-assistant"
HOST = "127.0.0.1"  # loopback only; the dashboard reaches it through its dev proxy
EXIT_CONFIG = 2
LIMIT_CONCURRENCY = 32
_log = get_logger("main")


def main() -> int:
    configure_logging()
    set_run_id(str(uuid.uuid4()))
    tracing = enabled_tracing_variables(os.environ)
    if tracing:
        # Names only, never values. Tracing would ship prompts, robot data and answers to
        # LangSmith, a third party nobody approved (ADR-0016): refuse rather than rely on habit.
        _log.error(
            "refusing to start: LangSmith tracing is enabled; unset these variables or set "
            "them to false",
            extra={"fields": {"variables": tracing}},
        )
        return EXIT_CONFIG
    try:
        settings = AssistantSettings()
    except ValidationError as error:
        for line in describe_errors(error):
            print(f"{_PROG}: error: {line}", file=sys.stderr)
        return EXIT_CONFIG
    _log.info(
        "assistant starting",
        extra={"fields": {"version": __version__, "host": HOST, "port": settings.assistant_port}},
    )
    uvicorn.run(
        create_app(settings),
        host=HOST,
        port=settings.assistant_port,
        log_config=None,  # our JSON handler (configure_logging) formats uvicorn's lines too
        access_log=False,  # the app logs one line per chat request, without the message
        server_header=False,
        # Open connections at most; past it uvicorn answers a plain-text 503 itself. This also
        # bounds the queue of chat requests waiting for an agent slot (see api.py).
        limit_concurrency=LIMIT_CONCURRENCY,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
