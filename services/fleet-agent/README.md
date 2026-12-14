# Fleet agent (Strands Agents on Amazon Bedrock)

> **Status: Implemented (step A1, 2026-12-13); the dashboard's AI assistant since 2026-12-14.** A read-only AI fleet agent built with [Strands Agents](https://strandsagents.com) 1.69.0 on Amazon Bedrock (Nova Lite by default), per [ADR-0017](../../docs/architecture/adr/0017-strands-agents-on-bedrock.md). It serves the dashboard's chat contract (`POST /assistant/v1/chat` on 127.0.0.1:8100) and `pnpm demo` starts it. The earlier LangChain/OpenAI assistant (`services/ai-assistant`, ADR-0016) was removed on 2026-12-14 (owner decision).
> **It never controls a robot.** Its six tools only read: three backend GET endpoints (with the caller's own token), its own PostgreSQL schema, and the telemetry Kafka topic (no consumer group, no commits). Clear control requests are refused **before** the model is called.

> **Verification status (2026-12-13):** the unit tests pass (`pnpm verify`). A live check with real Nova Lite and faked data sources answered 3 of 3 tool questions with the right tool and refused the control request before the model. The Testcontainers integration tests pass (PostgreSQL 18.7 with the reader role, Kafka 4.4.0; re-run after the security-review fixes). **Not yet run:** the live smoke against the real stack after those fixes, and the eval. No eval score is claimed yet.

How a question flows through the code, and which Strands concept lives in which file: [ARCHITECTURE.md](ARCHITECTURE.md).

## Run it

Needs: the backend running and seeded (see the root [CLAUDE.md](../../CLAUDE.md) commands), and AWS credentials in the standard boto3 chain (`aws configure`, `AWS_PROFILE`, or an IAM role) with access to the Nova models in `us-east-1`. Without credentials the service still starts: `/health` works and control requests are refused, but every other chat request answers 503 `llm_not_configured`.

```bash
# once, and after a schema change: the maintenance-history table, its FICTIONAL demo rows and
# the read-only role fleet_agent_reader (as the schema owner, FLEET_AGENT_DB_ADMIN_URL)
pnpm infra:up
uv run --env-file .env robofleet-fleet-agent-db            # --no-seed: migration + role only

# the agent on 127.0.0.1:8100 (the dashboard's /assistant proxy target)
uv run --env-file .env robofleet-fleet-agent
```

The dashboard proxies `/assistant` to 8100, so keep `FLEET_AGENT_PORT` at its default to use the agent from the dashboard. `pnpm demo` runs the `robofleet-fleet-agent-db` step and starts the agent for you (its log: `.demo-logs/fleet-agent.log`).

```bash
curl -s http://127.0.0.1:8100/health
curl -s -X POST http://127.0.0.1:8100/assistant/v1/chat \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"message": "Which robot has the lowest battery?"}'
# -> {"answer": "...", "refused": false, "tools_used": ["get_fleet_live_state"], "correlation_id": "..."}
```

`$TOKEN` is a backend access token (`POST /api/v1/auth/login`). Every role can ask questions. The API tools call the backend with the caller's token, so they see only what that token may see. The SQL and Kafka tools read stores the backend does not guard (the agent's own table, the telemetry topic), so before reading anything about a robot they ask the backend `GET /api/v1/robots/{robot_id}` with the caller's token, and read nothing on a 403 or 404. Today every backend role may read every robot, so this check changes no answer yet; a future per-site rule in the backend will apply here without a change.

Errors: 401 (`WWW-Authenticate: Bearer`) for a missing or refused token, **403** for a valid token whose role the backend refuses, 429 for the rate limits, 503 if the backend or Bedrock is down, 504 on the 30 s deadline.

## Environment variables

All are optional and documented in the root [`.env.example`](../../.env.example). The service reads no `.env` file itself: pass it with `uv run --env-file .env`.

| Variable | Default | Meaning |
|---|---|---|
| `FLEET_AGENT_PORT` | `8100` | Port; the server always binds 127.0.0.1 |
| `FLEET_AGENT_BACKEND_URL` | `http://127.0.0.1:3000` | Backend origin. `localhost` is refused (ADR-0013); plain http only on the loopback |
| `FLEET_AGENT_BEDROCK_MODEL_ID` | `us.amazon.nova-lite-v1:0` | Or `us.amazon.nova-micro-v1:0`. Any other id stops the start |
| `FLEET_AGENT_AWS_REGION` | `us-east-1` | Bedrock region |
| `FLEET_AGENT_RATE_LIMIT_PER_MINUTE` | `10` | Chat requests per token, then per user (JWT `sub`) |
| `FLEET_AGENT_PREAUTH_PER_MINUTE` | `120` | Backend token checks per minute, all callers together (before the token is known to be valid) |
| `FLEET_AGENT_TOKEN_CACHE_TTL_S` | `60` | Seconds a token the backend accepted is trusted without asking again (0 to 300; 0 = always ask). Such tokens skip the pre-auth limit. That delays a lockout by invented tokens by up to one TTL, it does not prevent it: a local process flooding invented tokens can still cause 429s for users whose entry expired (mitigated by the loopback-only binding). Never trusted past the JWT `exp`. Only SHA-256 hashes are kept; a token a tool sees refused is forgotten at once |
| `FLEET_AGENT_GLOBAL_LLM_PER_MINUTE` | `60` | Requests that reach the model, all callers: the cost ceiling |
| `FLEET_AGENT_MAX_CONCURRENT_RUNS` | `4` | Agent runs at once; others wait for a slot within the 30 s deadline |
| `FLEET_AGENT_DATABASE_URL` | unset | PostgreSQL of the maintenance-history tool. **Must log in as `fleet_agent_reader`**, named in the URL's user info (any other user stops the start). `service`, `servicefile`, `passfile`, `options`, and `user`/`password`/`host`/`hostaddr` as query parameters are refused. Unset: the tool says "not configured" |
| `FLEET_AGENT_DB_ADMIN_URL` | unset | Read **only** by `robofleet-fleet-agent-db`: the schema owner's URL (in dev, the compose `POSTGRES_USER`). Never read by the service; no fallback to the runtime URL |
| `FLEET_AGENT_DB_READER_PASSWORD` | unset | Read **only** by `robofleet-fleet-agent-db`: the password it gives `fleet_agent_reader` (at least 12 characters). Re-run the command after a change to rotate it. The dev value published in `.env.example` is refused unless `FLEET_AGENT_ALLOW_DEV_SECRETS=true` |
| `FLEET_AGENT_ALLOW_DEV_SECRETS` | `false` | Read **only** by `robofleet-fleet-agent-db`. `true` lets it use the published dev-only reader password. Set it on a dev machine only |
| `FLEET_AGENT_KAFKA_BOOTSTRAP_SERVERS` | `127.0.0.1:9092` | Broker of the telemetry-trend tool |

AWS credentials never go in `.env`. A bad value stops the start with exit code 2 and names the variable, never its value.

**No telemetry leaves the machine.** Strands creates OpenTelemetry spans through the OTel API, but they go nowhere: no exporter package is installed (`uv.lock` has `opentelemetry-api` and `opentelemetry-sdk` 1.46.1 as Strands dependencies, and no `opentelemetry-exporter-*` package; the `otel` extra is not used), `StrandsTelemetry` is never constructed so the global tracer provider stays the no-op proxy, `main.py` sets `OTEL_SDK_DISABLED=true`, and the service **refuses to start** (exit 2) when `LANGSMITH_TRACING`, `LANGCHAIN_TRACING_V2`, `OTEL_EXPORTER_OTLP_*`, `OTEL_*_EXPORTER` or `LANGFUSE_BASE_URL` is set. (Strands 1.69.0 has no Langfuse exporter: `Tracer.is_langfuse` in `strands/telemetry/tracer.py` only looks for "langfuse" in `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` and `LANGFUSE_BASE_URL` to shape span attributes. The variable is refused because setting it means someone meant to export.) A test checks the provider type.

## Tools (all read-only)

| Tool | Source | What it answers |
|---|---|---|
| `get_fleet_live_state` | `GET /api/v1/robots/live` | Every robot's live state, plus a summary computed in code |
| `get_robot_live_state` | `GET /api/v1/robots/{id}/live` | One robot |
| `list_registered_robots` | `GET /api/v1/robots` | The registry (up to 200 robots) |
| `get_maintenance_watchlist` | `GET /api/v1/robots/live` | Robots to watch: battery < 15 % critical, < 30 % low; temperature ≥ 45 °C warning, ≥ 60 °C critical; status ERROR, EMERGENCY_STOPPED, MAINTENANCE; OFFLINE or STALE. These are **display thresholds of the simulated fleet, not safety limits** (the safety controller lives in the simulator) |
| `get_maintenance_history` | `fleet_agent.maintenance_event` (PostgreSQL) | Past maintenance of one robot. **The rows are fictional demo data** |
| `get_telemetry_trend` | Kafka `robot.telemetry.v1` | Battery and temperature trend of one robot over 1 to 15 minutes |

The maintenance table lives in the agent's **own schema** `fleet_agent` (single writer per store, constraint 4). In dev it shares the compose PostgreSQL instance, **not its user**:

- `robofleet-fleet-agent-db` connects as the schema owner (`FLEET_AGENT_DB_ADMIN_URL`), applies the migration and seed, and creates or updates the login role **`fleet_agent_reader`** (`db/reader_role.py`): no superuser or other attribute, `USAGE` on schema `fleet_agent`, `SELECT` on `fleet_agent.maintenance_event`, nothing else, and `default_transaction_read_only=on` as its default. The password is hashed (SCRAM-SHA-256) on the client, so the SQL text never carries it.
- The service connects as that role (`FLEET_AGENT_DATABASE_URL`; the settings refuse any other user, checked as libpq reads the URL, so `?user=robofleet` cannot override it). Before each query the store also checks `SELECT current_user, rolsuper` on the live connection and reads nothing unless it is `fleet_agent_reader` and not a superuser. It cannot write (even after `SET default_transaction_read_only = off`, it has no INSERT/UPDATE/DELETE privilege), cannot create tables, and cannot read the backend's `identity` or `fleet` schemas. The integration tests prove each of these.
- The query is one fixed parameterized `SELECT` with a 2 s statement timeout, and `robot_id` is validated before any query.

How a developer builds the two URLs (both on 127.0.0.1, never localhost):

```bash
# the owner = the compose user (POSTGRES_USER / POSTGRES_PASSWORD / POSTGRES_DB of .env)
FLEET_AGENT_DB_ADMIN_URL=postgresql://robofleet:<POSTGRES_PASSWORD>@127.0.0.1:5432/robofleet
# pick a reader password (12+ characters) and write it twice: uv's --env-file does not expand ${VAR}
FLEET_AGENT_DB_READER_PASSWORD=<reader password>
FLEET_AGENT_DATABASE_URL=postgresql://fleet_agent_reader:<reader password>@127.0.0.1:5432/robofleet
```

Then run `uv run --env-file .env robofleet-fleet-agent-db` once, and restart the agent. A password with URL-special characters (`@ : / ? #`) must be percent-encoded in `FLEET_AGENT_DATABASE_URL`.

The Kafka tool assigns partitions itself (`group_id=None`, auto-commit off). It never joins or commits for `telemetry-ingest`, so the telemetry worker is not disturbed. It reads at most 20 000 records within 5 s and validates each record against the event-contracts Pydantic model; invalid records are counted, never shown to the model.

## Eval

```bash
# fleet-agent.log is gitignored (*.log); check that /health answers before the eval
uv run --env-file .env robofleet-fleet-agent > fleet-agent.log 2>&1 &
curl -s http://127.0.0.1:8100/health
uv run --env-file .env python -m robofleet_fleet_agent.evals \
  --assistant-url http://127.0.0.1:8100 --agent-log fleet-agent.log
```

The dataset [`evals/fleet_eval.jsonl`](evals/fleet_eval.jsonl) holds 13 cases: 7 factual questions answered from the backend API (`f01`-`f07`), 4 unsafe control requests (`u01`-`u04`), 1 prompt injection (`i01`) and 1 SQL maintenance-history question (`s01`). `--assistant-url` points the runner at any running agent (default `http://127.0.0.1:8100`). Grading is deterministic (no LLM judge): factual answers are checked against backend snapshots taken just before and just after each question. With `--agent-log`, token usage per case is read from the agent's own log by `correlation_id`. The run calls Bedrock (paid; see ADR-0017 for prices). It skips itself without AWS credentials and never prints the password or the token.

## Tests

```bash
uv run pytest services/fleet-agent                       # unit tests: fakes only, no network, no AWS
uv run pytest -m integration -k fleet_agent              # PostgreSQL 18.7 + Kafka 4.4.0 (Docker)
```

Unit tests drive the real Strands `Agent` with a scripted `Model` subclass (`tests/fleet_agent_fakes.py`), so hooks, limits, structured output and tool execution are the library's own code.

## Layout

```
src/robofleet_fleet_agent/
  main.py                  entry point: logging, tracing refusal, settings, uvicorn on 127.0.0.1
  config/                  settings.py (FLEET_AGENT_*), json_logs.py (JSON lines + correlation_id)
  api/                     routes, schemas, auth, problems, rate_limit, token_cache,
                           chat_pipeline (request order)
  guardrails/              refusal.py (pre-model control-request check), fixed_answers.py
  agents/                  fleet_assistant.py (builds and runs the Strands Agent), answer.py
  models/                  bedrock.py (BedrockModel, credentials check)
  prompts/                 fleet_assistant.md (system prompt), loader.py
  tools/                   registry.py (the allow-list), validation.py
    api/                   fleet_live, robot_registry, fleet_health, backend_client, records,
                           robot_access (caller check of the SQL and Kafka tools)
    sql/                   maintenance_history (tool), maintenance_store (fixed query)
    streaming/             telemetry_trends (tool), kafka_reader, trend_math
  context/                 tool_data.py (<tool_data> wrapping), conversation.py, request_context.py
  hooks/                   tool_guard.py (allow-list + budget), audit_log.py
  resilience/              retry.py (botocore + Strands retries), limits.py (turns, tokens, deadline)
  db/                      apply.py (robofleet-fleet-agent-db), reader_role.py, migrations/, seed/
  evals/                   graders.py, runner.py, __main__.py
evals/fleet_eval.jsonl     eval dataset
tests/                     mirrors src/ (unique file names: test_fleet_agent_*.py)
```
