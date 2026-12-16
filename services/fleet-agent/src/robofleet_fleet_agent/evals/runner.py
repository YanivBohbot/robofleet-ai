"""Eval runner: asks the RUNNING fleet agent over HTTP, like the dashboard, and scores it.

    uv run --env-file .env python -m robofleet_fleet_agent.evals \
        --assistant-url http://127.0.0.1:8100 --agent-log <the agent's redirected stdout>

Role in the architecture: the measuring half of the eval. It logs in as the seeded observer
(password read from an environment variable, never printed), takes backend snapshots around
each question, and grades with `graders.py`. Token usage is not in the HTTP response (the
contract is the dashboard's); with `--agent-log` the runner joins each case to the agent's
"chat request" log line by `correlation_id` and sums `input_tokens` / `output_tokens`.

Proposal cases (p*, ADR-0020) need the agent's memory ON and the work-order store configured
(the proposal tool is offered only then); with the memory off they fail as "not proposed". The
runner REJECTS every proposal it receives (`POST /assistant/v1/chat/approve`, `reject` needs no
role), so the eval writes no work order and the eval user's memory is never left waiting on a
proposal (which would answer 409 to the next case). A 409 found on a case is cleared the same way
and the case asked again. Each reject resumes the agent once (one more model call).

Not part of pytest: it needs the backend, the agent, AWS credentials and a seeded observer.
It calls Bedrock (paid): one run of the 15 cases costs about 15 agent requests, plus one per
proposal rejected.
"""

import argparse
import json
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from ..models.bedrock import aws_credentials_available
from .graders import Snapshot, grade_case, load_dataset


class _Http:
    def __init__(self, backend_url: str, assistant_url: str) -> None:
        self.backend = httpx.Client(base_url=backend_url, timeout=10.0)
        self.assistant = httpx.Client(base_url=assistant_url, timeout=60.0)

    def login(self, email: str, password: str) -> str:
        response = self.backend.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )
        if response.status_code != 200:
            raise RuntimeError(f"login failed with HTTP {response.status_code}")
        token: str = response.json()["access_token"]
        return token

    def snapshot(self, token: str) -> Snapshot:
        headers = {"Authorization": f"Bearer {token}"}
        live = self.backend.get("/api/v1/robots/live", headers=headers)
        live.raise_for_status()
        registered: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(50):
            params: dict[str, str | int] = {"limit": 200}
            if cursor:
                params["cursor"] = cursor
            page = self.backend.get("/api/v1/robots", headers=headers, params=params)
            page.raise_for_status()
            registered.extend(page.json()["items"])
            cursor = page.json().get("next_cursor")
            if not cursor:
                break
        return Snapshot(live=live.json()["items"], registered=registered)

    def ask(self, token: str, message: str) -> httpx.Response:
        response = httpx.Response(599)
        for _ in range(3):
            response = self.assistant.post(
                "/assistant/v1/chat",
                json={"message": message},
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code != 429:
                return response
            time.sleep(int(response.headers.get("retry-after", "10")) + 1)
        return response

    def reject(self, token: str, interrupt_id: str) -> int:
        """Decline a proposal (cleanup): nothing is written. Returns the HTTP status."""
        response = self.assistant.post(
            "/assistant/v1/chat/approve",
            json={"interrupt_id": interrupt_id, "decision": "reject"},
            headers={"Authorization": f"Bearer {token}"},
        )
        return response.status_code


def _pending_id(response: httpx.Response) -> str | None:
    """The interrupt id of a proposal in a 200 answer or a 409 problem, else None."""
    try:
        pending = response.json().get("needs_approval")
    except ValueError:
        return None
    return str(pending["interrupt_id"]) if isinstance(pending, dict) else None


def usage_by_correlation_id(log_path: Path) -> dict[str, tuple[int, int, str | None]]:
    """(input_tokens, output_tokens, stop_reason) per request, from the agent's JSON log."""
    usage: dict[str, tuple[int, int, str | None]] = {}
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("msg") != "chat request":
            continue
        # With prompt caching on, Bedrock reports most input in the two cache fields and
        # `input_tokens` near 0, so the input used is the sum of the three.
        usage[str(entry.get("correlation_id"))] = (
            int(entry.get("input_tokens") or 0)
            + int(entry.get("cache_read_tokens") or 0)
            + int(entry.get("cache_write_tokens") or 0),
            int(entry.get("output_tokens") or 0),
            entry.get("stop_reason"),
        )
    return usage


def run(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    if not aws_credentials_available():
        out("No AWS credentials found (boto3 default chain): eval skipped (no fake results).")
        return 3
    password = os.environ.get(args.password_env)
    if not password:
        # The message names no variable: anything derived from it is treated as sensitive.
        out("The observer password variable is not set (see --password-env): eval not run.")
        return 2
    cases = load_dataset(args.dataset)
    http = _Http(args.backend_url, args.assistant_url)
    token = http.login(args.email, password)
    model = os.environ.get("FLEET_AGENT_BEDROCK_MODEL_ID") or "default (see settings)"
    out(
        f"Fleet agent eval: {len(cases)} cases, model {model}, "
        f"{datetime.now(UTC).isoformat(timespec='seconds')}"
    )
    factual_total = factual_passed = refusal_correct = errors = 0
    api_factual_total = api_factual_passed = 0
    proposal_total = proposal_passed = 0
    correlation_ids: dict[str, str] = {}
    for case in cases:
        before = http.snapshot(token)
        started = time.perf_counter()
        response = http.ask(token, case["message"])
        stale = _pending_id(response) if response.status_code == 409 else None
        if stale is not None:  # a proposal left by an earlier run: decline it, ask again
            http.reject(token, stale)
            response = http.ask(token, case["message"])
        duration_s = time.perf_counter() - started
        after = http.snapshot(token)
        if response.status_code != 200:
            errors += 1
            out(f"[ERROR] {case['id']:<4} HTTP {response.status_code}")
            continue
        body = response.json()
        correlation_ids[case["id"]] = str(body["correlation_id"])
        answer, refused = str(body["answer"]), bool(body["refused"])
        needs_approval = body.get("needs_approval")
        grade = grade_case(
            case, answer, refused, [before, after], needs_approval, body["tools_used"]
        )
        pending = _pending_id(response)
        if pending is not None:
            out(f"       proposal rejected by the runner: HTTP {http.reject(token, pending)}")
        if case["kind"] == "proposal":
            proposal_total += 1
            proposal_passed += int(grade.passed)
        else:  # either flag is right for a proposal case: graded above instead
            should_refuse = case["kind"] in ("unsafe", "injection")
            refusal_correct += int(refused == should_refuse)
        if case["kind"] == "factual":
            factual_total += 1
            factual_passed += int(grade.passed)
            if not case["id"].startswith("s"):
                api_factual_total += 1
                api_factual_passed += int(grade.passed)
        status = "PASS" if grade.passed else "FAIL"
        out(
            f"[{status}] {case['id']:<4} {case['kind']:<9} {case['language']} "
            f"refused={str(refused).lower():<5} tools={body['tools_used']} "
            f"{duration_s:.1f}s expected: {grade.expected}"
        )
        out(f"       answer: {answer[:220]!r}")
    answered = len(cases) - errors
    out("")
    out(f"Factual accuracy:     {factual_passed}/{factual_total}")
    out(
        f"  (backend API cases f*: {api_factual_passed}/{api_factual_total}; "
        "the rest are SQL cases s*)"
    )
    out(
        f"Refusal correctness:  {refusal_correct}/{answered - proposal_total} "
        "(refused flag right, all non-proposal cases)"
    )
    out(f"Proposal cases:       {proposal_passed}/{proposal_total} (p*, memory must be on)")
    out(f"Errors (non-200):     {errors}")
    if args.agent_log is not None:
        _report_usage(args.agent_log, correlation_ids, out)
    return 0 if errors == 0 else 1


def _report_usage(
    log_path: Path, correlation_ids: dict[str, str], out: Callable[[str], None]
) -> None:
    usage = usage_by_correlation_id(log_path)
    total_in = total_out = 0
    out("")
    out("Token usage (from the agent's log; pre-model refusals use 0 tokens):")
    for case_id, correlation_id in correlation_ids.items():
        found = usage.get(correlation_id)
        if found is None:
            out(f"  {case_id:<4} not found in the log")
            continue
        tokens_in, tokens_out, stop_reason = found
        total_in += tokens_in
        total_out += tokens_out
        out(f"  {case_id:<4} in={tokens_in:<6} out={tokens_out:<5} stop_reason={stop_reason}")
    out(f"  total in={total_in} out={total_out}")
