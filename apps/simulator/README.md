# robofleet-simulator

> **Status:** core **implemented** (P1-08). It covers the sim clock, scenarios, robot models, failure injection, deterministic events and an `InMemorySink`. The backend registration and the `KafkaSink` are **implemented** (P1-09): unit tests with fakes, and an integration test against a real `apache/kafka:4.4.0` broker (Testcontainers). The manual end-to-end run against the local backend and infrastructure is still pending. "Go to this point" missions and a simulated emergency stop are **implemented**, and so is the simulator side of the command channel that carries them ([ADR-0026](../../docs/architecture/adr/0026-robot-command-channel.md)), tested against a local WebSocket server. The robot side of manual driving, with a 300 ms watchdog, is **implemented** ([ADR-0027](../../docs/architecture/adr/0027-manual-driving.md)); the backend and the dashboard send the orders. Design: [robotics-integration.md](../../docs/architecture/robotics-integration.md), [ADR-0009](../../docs/architecture/adr/0009-simulation-strategy-and-robot-adapter.md).

This is a Stage A simulator: a deterministic, multi-robot telemetry source that runs without hardware, ROS or a GPU. **It simulates; it is not certified functional safety.**

## Run

```bash
uv run robofleet-sim apps/simulator/scenarios/warehouse-1.yaml --duration-s 10 --real-time-factor 0
```

The events go to stdout as JSON lines, and a summary (`steps= emitted= dropped=`) goes to stderr.

### Publish to Kafka (`--sink kafka`)

Needs `pnpm infra:up` and the backend running (see the root CLAUDE.md). uv loads the `.env` file:

```bash
uv run --env-file .env robofleet-sim apps/simulator/scenarios/warehouse-1.yaml --sink kafka
```

1. The simulator logs in with its service account (role `SIMULATOR`, which allows only the robot registration and the command channel, ADR-0011): **once** for the registration, then for the command channel, which keeps its token between connections.
2. It registers each scenario robot with `POST /api/v1/robots`. A restart creates no duplicates: the backend answers 200 for an identical robot. A 409 (same serial, different attributes) stops the run.
3. Only then does it create the producer, check that `robot.telemetry.v1` exists, and run. Events are keyed by `robot_id`, with the headers `event_type`, `schema_version` and `correlation_id`. The bytes are the same as in stdout mode run with the same `--boot-epoch`. Every Kafka-mode event carries `payload.boot_epoch`: the Unix time in ms at which the run started (or `--boot-epoch N`), so a restarted simulator updates the live state at once while its sequences start again at 0 (ADR-0018). The boot epoch also seeds the `event_id`s, so a new run never reuses an id of an earlier run (see Determinism). Stdout mode leaves the field out unless `--boot-epoch` is given, so its output stays reproducible.
4. During the run it keeps the [command channel](#command-channel) open to the backend. Losing it never stops the run.
5. At the end it flushes. If any event failed or stayed undelivered, it exits 1.

| Variable | Default | Notes |
|---|---|---|
| `SIM_API_PASSWORD` | (none, required) | The service account password |
| `SIM_API_EMAIL` | `simulator@robofleet.local` | |
| `SIM_API_BASE_URL` | `http://127.0.0.1:3000` | |
| `SIM_IN_CLUSTER` | `false` | `true` only inside a Kubernetes pod (refused unless `KUBERNETES_SERVICE_HOST` is set): also allows plain `http` to a Service's absolute name (below). Any value other than `true`/`false` is a configuration error |
| `KAFKA_BOOTSTRAP_SERVERS` | `127.0.0.1:9092` | Never `localhost`: on Windows it resolves to IPv6 first (ADR-0013) |

Logs are JSON lines on stderr, each with the run's `correlation_id`. The same id is in every event and in the `X-Correlation-Id` header of the registration requests. A failure ends with one `robofleet-sim: error: ...` line. Exit codes: 0 success, 1 registration or Kafka failure, 2 usage or configuration error.

Retries: login is retried only on `ConnectError` and `ConnectTimeout`, where no request reached the backend. Login is throttled to 5 requests per minute per client IP. The bucket is in memory, one per backend process. On the loopback the simulator therefore shares it with every other login to the same backend from 127.0.0.1, such as the owner's own logins or a script hitting the dev backend. A separate backend process, like the one `pnpm --filter @robofleet/backend test:int` starts, has its own bucket. A login that may have reached the backend (read or write timeout, protocol error, 429, 5xx) therefore fails at once instead of spending more slots. Robot registration is retried on transport errors, 5xx and 429, with a bounded exponential backoff and a capped `Retry-After`. Other 4xx responses are not retried.

`SIM_API_BASE_URL` must be a plain origin: no `user:password@`, no path, query or fragment. Plain `http` is accepted only for `127.0.0.1`, `::1` and `localhost`; any other host needs `https`, because the service-account password is in the login body.

**In-cluster mode** (`SIM_IN_CLUSTER=true`, ADR-0021 code change 2, off by default; the Helm chart sets it). It is refused unless `KUBERNETES_SERVICE_HOST` is set (the kubelet sets it in every container): outside a pod, `.local` names can be answered by mDNS or LLMNR on the LAN. Plain `http` is then also accepted for exactly `<service>.<namespace>.svc.cluster.local.`: two RFC 1123 labels, that fixed suffix and **one trailing dot**, as in `http://backend.robofleet.svc.cluster.local.:3000`. The dot makes the name absolute. Without it the name has 4 dots, under the pods' default `ndots:5`, so the resolver first tries it with each search-list suffix appended (including any search domain the node inherited from its host), and a wildcard record there would receive the login in clear text. Everything else still needs `https`:
- a relative name: the full name without its trailing dot, a short or partial one (`backend`, `backend.robofleet`), or two trailing dots;
- an IP address, a ClusterIP included: an address can be anywhere;
- another cluster domain, a pod or other DNS form, a name that only contains the suffix (`...svc.cluster.local.evil.test`), a percent-encoded or non-ASCII name.

A port outside 1-65535 is refused in every mode.

In the cluster the login crosses the pod network in clear text: NetworkPolicies (step K6), not the loopback rule, are meant to be the control there. They are in the chart since K6 but **not enforced on the laptop's kind cluster** (see `infrastructure/helm/README.md`, step K6), so there that control is absent. This is a security review item (`security-reviewer`). Text from the backend's error responses is untrusted: control characters are escaped and each field is capped before it is printed.

The capabilities sent for every simulated robot are fixed (`SIM_CAPABILITIES` in `registration.py`). Changing them turns the next start into a 409 for each robot already registered.


### Container image (Kubernetes step K1, ADR-0021)

```bash
docker build -f apps/simulator/Dockerfile -t robofleet/simulator:dev .   # from the repository root
docker run --rm robofleet/simulator:dev                                             # warehouse-1, 10 s, stdout
```

The entry point is `robofleet-sim`, the scenarios are in `/app/scenarios`, and it runs as uid 10001. Pass your own arguments to run it against Kafka (`scenarios/warehouse-1.yaml --sink kafka --duration-s 86400 --real-time-factor 1`). In the cluster (step K4) the chart runs it this way with `SIM_IN_CLUSTER=true` and `SIM_API_BASE_URL=http://backend.<namespace>.svc.cluster.local.:3000`, after an init container waited for the backend and the seed ([infrastructure/helm/README.md](../../infrastructure/helm/README.md)).

## Missions and emergency stop

> A simulated stop, **not certified functional safety**. The commands arrive through the [command channel](#command-channel), in Kafka mode only. A run without commands gives the same events as before.

| `Robot` method | Behaviour |
|---|---|
| `start_mission(mission_id, x_m, y_m)` | Drives to the point (arrival within 0.3 m), then resumes the patrol. Returns `None` when accepted, or a `Refusal`: `emergency_stop_active`, `outside_warehouse` (also NaN and infinity), `manual_control_active`, `charging_or_returning`, `low_battery`, `another_mission_active`. Sending the active mission again (same id, same point) is accepted and does not restart it; the same id with another point is refused as `another_mission_active` |
| `cancel_mission(mission_id)` | Ends the active mission as `CANCELLED`. Returns the refusal `unknown_mission` if that mission is not active |
| `emergency_stop()` | The active mission becomes `FAILED` (`emergency_stop`) at once. From the next step the speeds are 0, until the reset. Repeating it is harmless |
| `reset_emergency_stop()` | Allows motion again. The robot goes back to its patrol, or to its dock if the battery is low. The old mission never resumes. Repeating it is harmless |

- `robot.mission` is the active mission and `robot.last_mission` the last one that ended, with its status and failure reason. Only the last one is kept.
- A battery at 20 % or less during a mission ends it as `FAILED` (`low_battery`), and the robot goes to its dock.
- The stop cuts motion only. A robot stopped on its dock keeps charging, does not leave at 95 %, and finishes its charge after the reset.
- The stop is instant: the model has no inertia and no braking distance.
- Telemetry and heartbeats report `EXECUTING_MISSION` or `EMERGENCY_STOPPED`. `payload.mission` holds the id and the progress while a mission is active, and is null otherwise.

`safety_controller.py` owns the stop, the speed limits, the acceptance of missions and drivers, and the watchdog of manual driving. It does no I/O and reads no clock, so it works without Kafka, the backend or the network.

## Manual driving

> A simulation, **not certified functional safety**: no obstacle detection, no acceleration limit. This is the robot side ([ADR-0027](../../docs/architecture/adr/0027-manual-driving.md)). The orders come from the dashboard, through the backend.

| `Robot` method | Behaviour |
|---|---|
| `start_manual(session_id)` | Mode `MANUAL`: the robot stands still until the first order. Refused with `emergency_stop_active`, `charging_or_returning` or `another_mission_active`, never for a low battery. A new session replaces the current one, at speed 0 |
| `drive(session_id, sequence, linear_mps, angular_radps)` | One motion order. Returns `False` when it is ignored: another session, a `sequence` that is not greater than the last one, or more than 1.0 m/s or 1.5 rad/s (also NaN and infinity) |
| `end_manual(session_id)` | The robot patrols again, or goes to its dock if the battery is low. `unknown_session` if this session is not the current one |

| Silence since the last accepted order | Result |
|---|---|
| Up to 300 ms | The robot keeps the ordered speeds |
| The next step (350 ms) | Speed 0, state `HALTED`. A newer order moves it again |
| 5 s | The session ends, mode `WAITING`: it stands still until a mission or a new driver, whatever its battery |

- Time is the sum of the simulation steps, so the 300 ms are real time only with a real-time factor of 1.
- An emergency stop ends the session at once. After the reset the robot patrols, and the old orders are ignored.
- Telemetry reports `MOVING` (also in reverse or turning on the spot) or `IDLE`. A waiting robot is `IDLE`.
- Blocked by the edge of the warehouse, the robot reports a speed of 0. When it slides along the edge, it reports its real forward speed.

## Command channel

Only with `--sink kafka` ([ADR-0026](../../docs/architecture/adr/0026-robot-command-channel.md)). The simulator opens one WebSocket for all its robots, to `SIM_API_BASE_URL` + `/api/v1/robot-channel` (`http` becomes `ws`, `https` becomes `wss`, with the same rules on hosts). It needs no new variable. The token goes in the `Authorization` header only. Proxies of the environment and redirects are ignored.

| Situation | What the simulator does |
|---|---|
| New connection | Sends `hello` with the state of each robot. The access token of the last login is reused |
| A command | Answers with one `command_result`. If the command ended a mission, `mission_finished` comes after the answer. A mission that ended before the command is reported before the answer |
| Late command (`expires_at`, compared with the wall clock) | `expired`, except an emergency stop, which is always executed. The clocks of the backend and the simulator must agree |
| Same `command_id` again | Same answer, not executed again (the last 256 are remembered) |
| `START_MISSION` for a mission that already ended | `invalid_command`, on every robot |
| Invalid message | Logged without its content, then the connection is closed (code 1008) and opened again |
| Robot in a simulated `network_drop` | It neither receives nor answers, and the command is not executed. When the drop ends, a new `hello` with this robot only tells its state. The other robots keep the same connection |
| `START_MANUAL` for a session that already ended | `invalid_command`, on every robot |
| A `drive` order | No answer. A late one (`expires_at`) is ignored, like the other bad orders of [Manual driving](#manual-driving) |
| A robot is driven | Sends `driving_state` 10 times per second (each step if a step is longer than 100 ms), then once with `ENDED` and the reason |
| Connection lost | The robots go on: a mission finishes, an emergency stop holds, a robot driven by hand stops after 300 ms and waits after 5 s. The next `hello` tells the last mission, and a driving session that ended meanwhile is told after it. Nothing else is sent again |

- **Waits between two attempts:** 1, 2, 5, then 10 s. They start again at 1 s after a connection of at least 60 s.
- **Logins:** a new one only when the token (15 minutes) has less than 60 s left, or when the backend refused it with 401. Two logins are at least 20 s apart, failed ones included, because all the programs of the same address share 5 logins per minute.
- **Dead connection:** a ping every 2 s with 3 s to answer, so it is noticed in at most 5 s.
- **Measured stop:** each time the watchdog halts a robot, the log line `no valid driving order, robot halted` gives `silence_s`, the real time since the last accepted order.
- **The simulation never waits for the channel.** Messages go through a queue, and commands run between two steps on the same event loop.

## Layout

| Module | Role |
|---|---|
| `clock.py` | `SimClock`: fixed integer-millisecond steps, with optional real-time pacing |
| `scenario.py` | Strict YAML scenario model: unknown keys and rates that are not a whole number of steps are errors |
| `robot.py` | Unicycle kinematics, waypoint following with a proportional heading controller, missions, manual driving, return-to-dock and charging, first-order thermal model |
| `safety_controller.py` | Local simulated safety controller: emergency stop latch, speed limits, acceptance of missions and drivers, watchdog (ADR-0008, ADR-0027) |
| `manual_driving.py` | One manual driving session: last accepted order and state |
| `events.py` | Envelopes for `robot.telemetry.received` and `robot.heartbeat.received` (schema 1.1), with one per-robot sequence counter and the injected `boot_epoch` (ADR-0018); canonical JSON |
| `ids.py` | Seeded UUIDv7, exact Unix milliseconds, and RFC 3339 timestamps with millisecond precision |
| `event_outputs.py` | The `TelemetrySink` port, plus `InMemorySink` (with a digest) and `JsonLinesSink` |
| `kafka_sink.py` | `KafkaSink`: classic `confluent_kafka.Producer`, `acks=all`, idempotence, a `poll(0)` task, flush in a thread at close |
| `registration.py` | Login and idempotent robot registration over `httpx`, with bounded retries |
| `config.py` | Kafka-mode settings from environment variables |
| `command_channel.py` | The WebSocket to the backend: commands, answers, ends of missions, driving orders, reconnection (ADR-0026) |
| `driving_reports.py` | `driving_state` messages and the log line of each halt (ADR-0027) |
| `run_with_kafka.py` | Wiring: register, then check the topic, then run on the `KafkaSink` with the command channel open |
| `logs.py` | JSON log lines on stderr carrying `correlation_id` |
| `engine.py` | The step loop: robots in scenario order, failure windows `[start, end)`, network drops |

## Determinism

The same scenario and seed always produce the same bytes. `tests/test_engine.py` keeps the SHA-256 of a 180 s golden run. CI checks it on Linux, and it was recorded on Windows. These rules make that hold:
- Time comes only from `SimClock`.
- All randomness comes from NumPy PCG64 generators seeded by `(seed, robot_index)`. When a boot epoch is set (Kafka mode, or `--boot-epoch`), the `event_id` generator is seeded by `(seed, robot_index, boot_epoch)` instead. The scenario epoch is fixed, so `occurred_at`, and with it the UUIDv7 time field, repeats on every run: only the random bits keep a restarted run's ids apart from the previous run's, which the `event_id` dedupe needs. The same boot epoch still gives the same ids. Physics and noise never depend on the boot epoch.
- The iteration order is fixed.
- Commands run on the simulator's asyncio loop, between two steps. The same commands at the same simulated times give the same bytes.
- Floats are rounded to fixed precision.
- JSON keys are sorted.

If you change a model on purpose, update `GOLDEN_SHA256` in the same PR and give the reason in the PR description.

## Tests

- `uv run pytest`: the unit tests. The registration tests use `httpx.MockTransport`, the `KafkaSink` tests use a fake producer, and the command channel tests use a real WebSocket server on the loopback. No Docker needed.
- `uv run pytest -m integration`: the `KafkaSink` against a real `apache/kafka:4.4.0` broker (Testcontainers, needs Docker). It checks the count, keys, headers, per-robot ordering and contract validity of the records it reads back, and that their bytes match an in-memory run. CI runs it in the Python job.
