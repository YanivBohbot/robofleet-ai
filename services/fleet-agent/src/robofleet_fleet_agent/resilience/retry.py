"""Retries for Amazon Bedrock: what is retried, by whom, and how long it may take.

Used by `models/bedrock.py` (the boto client) and `agents/create_agent.py` (the agent). Two
bounded layers, each for a case the other cannot see, so both fit the 30 s request deadline:

1. botocore (`bedrock_client_config`): `standard` mode, 3 attempts, jittered backoff for
   throttling, 5xx and connection errors; 5 s connect and 20 s read timeouts.
2. Strands (`model_retry_strategy`): throttling reported INSIDE the response stream, after
   botocore returned, becomes `ModelThrottledException`.

Strands concept: a model retry strategy. `ModelRetryStrategy` retries a failed model call with
backoff; here 2 attempts in total (one retry), 1 s then at most 2 s, because the default (6
attempts, up to 240 s) could never fit the deadline (strands 1.70.0,
`strands/retry/model_retry_strategy.py`; `event_loop/_retry.py` only re-exports it).

Worst case: 3 x 2 = 6 rejected (unbilled) calls, and the deadline still stops the request.
"""

from botocore.config import Config
from strands import ModelRetryStrategy

BEDROCK_CONNECT_TIMEOUT_S = 5
BEDROCK_READ_TIMEOUT_S = 20
BOTOCORE_MAX_ATTEMPTS = 3
STRANDS_MAX_ATTEMPTS = 2


def bedrock_client_config() -> Config:
    """Passing a config replaces Strands' default one, so the timeouts are set here explicitly."""
    return Config(
        connect_timeout=BEDROCK_CONNECT_TIMEOUT_S,
        read_timeout=BEDROCK_READ_TIMEOUT_S,
        retries={"max_attempts": BOTOCORE_MAX_ATTEMPTS, "mode": "standard"},
    )


def model_retry_strategy() -> ModelRetryStrategy:
    return ModelRetryStrategy(max_attempts=STRANDS_MAX_ATTEMPTS, initial_delay=1, max_delay=2)
