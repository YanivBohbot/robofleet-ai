# What could go wrong, and what stops it

The rule: the instructions guide the model, and **the code protects**. Each line below holds even if the model does the opposite of what it was told.

| What could go wrong | What stops it | Where |
|---|---|---|
| the model moves a robot | no tool can: the backend client only knows GET, and a test checks it. A clear order is refused before the model | `agent/tools/robots/backend_client.py`, `safety/refuse_robot_orders.py` |
| the model refuses an order, but writes that it will try all the same | the user gets the fixed refusal instead. Not covered: the same promise when the model did not mark its answer as refused | `agent/structured_output/agent_answer.py`, `safety/false_promises.py` |
| the model creates a work order, or approves its own | the run stops until a human decides, and the role is checked again ([approval](approval.md)) | `agent/tools/maintenance/propose_maintenance.py`, `api/routes/approve_or_reject.py` |
| a note or a robot's name holds an order for the model | only known fields in a known format are kept, and the result is escaped, shortened and marked as data | `agent/tools/robots/clean_backend_records.py`, `agent/tools/mark_as_data.py` |
| such an order changes the user's preferences | the tool is offered only when the user's own message asks for it | `safety/preference_request.py` |
| such an order gets into the hints about earlier questions | only checked ids and fixed words are written there | `agent/state/fleet_state.py`, `agent/context/question_context.py` |
| the model invents a tool, or never stops | a list of allowed names, and the [limits](../ARCHITECTURE.md#the-limits) | `agent/hooks/tool_guard.py`, `agent/limits.py` |
| a user reads what their role may not see | every read uses the user's own token. PostgreSQL and Kafka do not know the user, so the backend is asked first: `check_robot_access` raises, and nothing is read | `agent/tools/robots/robot_access.py` |
| a user reads the memory of another, or invents a past conversation | the file is chosen from the id the backend gave; the client's `history` is never read | `agent/memory/conversation_memory.py` |
| the token leaks | it is never in the conversation, in the description of a tool, in an event or in a log. `FleetRequest` adds it to the calls, so no tool handles it | `agent/fleet_request.py`, `api/contract/stream_events.py` |
| an error shows an address or a password | errors keep the name of their class only. The model reads a fixed text, or the message of a `ToolError`, which we write ourselves | `agent/tools/check_arguments.py`, `agent/middleware/failed_tool_calls.py`, `api/contract/http_errors.py` |
| SQL is injected, or the database account does too much | one fixed query, and accounts that can do one thing (below) | `agent/tools/maintenance/maintenance_store.py` |
| reading Kafka disturbs the telemetry worker | no consumer group and no commit; 20,000 records and 5 s at most | `agent/tools/telemetry/kafka_reader.py` |
| somebody runs up the bill | four counters (below), and the backend is asked before the model | `api/security/` |
| the questions leave for a tracing service | nothing is installed to send them, and the service refuses to start if one is configured | `config/tracing_guard.py` |

What remains, and was accepted:

- Whoever registers a robot chooses its id and its site: letters without spaces, but they can form words that the model reads.
- When a user does ask to change a preference, a note read in the same conversation may influence the value.
- The incident notes are the same for every role ([incident notes](incident-notes.md#why-it-can-only-read)).

## The orders refused before the model

`is_control_request` (`safety/refuse_robot_orders.py`) cuts the message into parts and looks at how each one **starts**: a control verb, then a robot. "Stop robot 3" is refused; "why did robot 3 stop?" is a question. "Send" and "return" also ask for data, so they count only with a destination: "return robot 3 to base".

**When in doubt, it lets the message through.** A missed order costs one model call, and the model refuses it; a wrong refusal blocks a user who asked a real question. The tests list both sides (`tests/safety/test_fleet_agent_refuse_robot_orders.py`).

## The four counters

| Counter | Counted per | Why |
|---|---|---|
| token | the hash of the token | slows one client, before any work |
| pre-auth | all callers together | nobody has checked the token yet, so an invented token per request would escape the first counter |
| user | the id the backend gave | logging in again gives no new budget |
| model | all users together | the ceiling of the cost |

Accepted: a program that can reach the service can use up the pre-auth counter with invented tokens, and everybody then gets 429 for up to a minute. Outside Kubernetes, only this machine can: the service listens on 127.0.0.1 ([in Kubernetes](configuration.md#in-kubernetes)).

## The two PostgreSQL accounts

| Account | May | Used by |
|---|---|---|
| `fleet_agent_reader` | read the agent's two tables | the maintenance history |
| `fleet_agent_work_order_writer` | insert in the work-order table; not even read it | an approved proposal |

Neither can see the backend's tables. The settings refuse an address with another user, and each connection asks the database who it is before it does anything. The accounts are created by `robofleet-fleet-agent-db` (`database_setup/postgres/`).
