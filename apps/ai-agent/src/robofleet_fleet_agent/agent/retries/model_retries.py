"""When a call to the model fails: which errors are tried again, and how many times.

Strands concept: a retry strategy (`ModelRetryStrategy`), given to the agent as `retry_strategy`.
After a failed model call, Strands asks it whether to call again, and after which pause.

Two layers try again: botocore when a call is refused (`agent/models/bedrock_model.py`), Strands
when an answer that has begun fails: "too many requests", or an answer the model wrote badly. At
most 3 x 2 = 6 calls.
"""

from botocore.exceptions import EventStreamError
from strands import ModelRetryStrategy

STRANDS_MAX_ATTEMPTS = 2


class RetryBadlyWrittenAnswer(ModelRetryStrategy):
    """Nova sometimes writes a long answer in a wrong form, and Bedrock stops it. AWS says to ask
    again, which Strands does not do by itself."""

    def is_retryable(self, exception: Exception) -> bool:
        if isinstance(exception, EventStreamError):
            return bool(exception.response["Error"]["Code"] == "modelStreamErrorException")
        return super().is_retryable(exception)


def model_retry_strategy() -> ModelRetryStrategy:
    """One more try, after 1 s. Strands' default (6 attempts, up to 240 s) could never fit the
    30 s deadline of a request."""
    return RetryBadlyWrittenAnswer(max_attempts=STRANDS_MAX_ATTEMPTS, initial_delay=1, max_delay=2)
