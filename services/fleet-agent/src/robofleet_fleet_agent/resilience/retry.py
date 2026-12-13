"""Retries for Amazon Bedrock: what is retried, by whom, and how long it may take.

Role in the architecture: used by `models/bedrock.py` (the boto client) and
`agents/fleet_assistant.py` (the Strands agent). Two small layers, each for a case the other
cannot see, both bounded so they fit inside the 30 s request deadline:

1. **botocore, at request time** (`bedrock_client_config`): `standard` retry mode, 3 attempts in
   total. It retries throttling, 5xx and connection errors with jittered exponential backoff
   (a few seconds at most). Timeouts: 5 s to connect, 20 s to read.
2. **Strands, inside the response stream** (`model_retry_strategy`): with streaming, Bedrock can
   report throttling in the middle of the stream, after botocore has returned. Strands maps it
   to `ModelThrottledException` (strands 1.69.0, `strands/models/bedrock.py`) and its
   `ModelRetryStrategy` retries the model call: 2 attempts, 1 s then 2 s. The default (6
   attempts, 4 s to 240 s) could never fit the deadline.

Worst case under heavy throttling: 3 x 2 = 6 rejected calls (rejected calls are not billed), and
the overall deadline still stops the request (`resilience/limits.py`).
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
