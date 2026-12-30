"""Who may call the assistant, and how often.

- `access_check.py`: the token and its limit, who is asking and their role (the backend says),
  the shared and per-user limits.
- `bearer_token.py`: the token's shape and the correlation id.
- `rate_limits.py`: the sliding-window limiter and its keys.

The order of the checks is in `ARCHITECTURE.md`, section 4.1.
"""
