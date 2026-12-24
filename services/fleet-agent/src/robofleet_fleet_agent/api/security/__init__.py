"""Who may call the assistant, and how often.

- `bearer_token.py`: the token's shape (step 1) and the correlation id.
- `access_check.py`: the backend's verdict on the token, the per-user limit, the approver role.
- `token_cache.py`: the tokens the backend accepted recently (they skip the pre-auth limit).
- `rate_limits.py`: the sliding-window limiters and their keys.

The whole flow, with the file that owns each step, is in `ARCHITECTURE.md`, section 4.1.
"""
