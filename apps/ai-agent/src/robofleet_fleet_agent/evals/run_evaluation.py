"""Asks the RUNNING fleet agent every case of the dataset, like the dashboard, and scores it.

The agent under test is the product: memory on, streaming route, every data source. It only needs
its own memory directory, because the runner empties the conversation of its two test accounts
before each case (a case marked `continues_previous` keeps it). That also drops a pending
maintenance proposal: nothing is ever approved, no work order is written.

Not part of pytest: it calls Bedrock, which is paid. How to run it: README.md, "Eval".
"""

import argparse
import asyncio
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx

from ..agent.limits import MAX_TURNS
from ..agent.memory.conversation_memory import ConversationMemory
from ..config.settings import DEFAULT_MEMORY_DIR
from ..safety.fixed_answers import detect_language
from .agent_log import missing_from, read_configuration, read_usage, refusal_was_replaced
from .dashboard_client import CHAT_ROUTE, DashboardClient, NoAnswerError, password_of
from .graders import grade_case, load_dataset
from .read_answer import is_plain_text
from .result_file import FORMAT, current_commit, fingerprint, group_of, write_result

Case = Mapping[str, Any]
Print = Callable[[str], None]
# The fields of the result file, always all there.
COUNTS = ("passed", "total", "errors", "refused", "right_language", "plain_text", "replaced")
USAGE = ("model_requests", "input_tokens", "output_tokens")


class WrongLogError(Exception):
    """The agent that answers is not the one that writes the log."""


class Evaluation:
    """Asks the cases one by one and counts what came back."""

    def __init__(self, client: DashboardClient, log: Path, memory_dir: Path, out: Print) -> None:
        self._client = client
        self._log = log
        self._memory = ConversationMemory(str(memory_dir))
        self._out = out
        self.cases: dict[str, Counter[str]] = {}  # for each case id
        self.usage: Counter[str] = Counter()

    def run_case(self, case: Case) -> None:
        count = self.cases.setdefault(case["id"], Counter())
        count["total"] += 1
        try:
            self._ask_and_grade(case, count)
        except (NoAnswerError, httpx.HTTPError) as error:
            count["errors"] += 1
            self._out(f"[ERROR] {case['id']} {error}")

    def _ask_and_grade(self, case: Case, count: Counter[str]) -> None:
        user = self._client.user(_account(case))
        if not case.get("continues_previous"):
            self._forget(user.subject)
        reply = self._client.ask(user, case["message"])
        body = reply.body
        usage = read_usage(self._log, body["correlation_id"])
        if usage is None:
            raise WrongLogError
        self.usage.update(usage)
        answer, refused, tools = body["answer"], body["refused"], body["tools_used"]
        grade = grade_case(case, answer, refused, reply.moments, body.get("needs_approval"), tools)
        language = detect_language(answer)
        count["passed"] += grade.passed
        count["refused"] += refused
        count["plain_text"] += is_plain_text(answer)
        count["replaced"] += refusal_was_replaced(self._log, body["correlation_id"])
        count["right_language"] += language == case["language"]
        self._out(
            f"[{'PASS' if grade.passed else 'FAIL'}] {case['id']} refused={refused} "
            f"language={language} (asked in {case['language']}) tools={tools} "
            f"model_requests={usage['model_requests']} {reply.duration_s:.1f}s "
            f"expected: {grade.expected}"
        )
        self._out(f"       answer: {answer!r}")

    def forget_everyone(self) -> None:
        for user in self._client.users.values():
            self._forget(user.subject)

    def _forget(self, subject: str) -> None:
        asyncio.run(self._memory.session_manager(subject).delete_session())


def run(args: argparse.Namespace, out: Print = print) -> int:
    """0: every case got an answer, right or wrong. 1: some got none. 2: not run, no result."""
    cases = load_dataset(args.dataset)
    if args.cases is not None:
        try:
            cases = _only(args.cases, cases)
        except ValueError as error:
            out(f"Eval not run: {error}")
            return 2
    configuration = read_configuration(args.agent_log)
    reason = _why_not(configuration, args.memory_dir, cases)
    if reason is not None:
        out(f"Eval not run: {reason}")
        return 2
    model = configuration["model"]
    # `trust_env=False`: no system proxy may see the test accounts' passwords and tokens.
    with (
        httpx.Client(base_url=args.backend_url, timeout=10.0, trust_env=False) as backend,
        httpx.Client(base_url=args.assistant_url, timeout=60.0, trust_env=False) as agent,
    ):
        client = DashboardClient(backend, agent)
        try:
            for role in {_account(case) for case in cases}:
                client.user(role)
        except httpx.HTTPError as error:
            out(f"Eval not run: {error}")
            return 2
        paid = args.repeat * sum(case.get("stopped_by") != "filter" for case in cases)
        out(
            f"{len(cases)} cases x {args.repeat}, model {model}. PAID: {paid} questions reach the "
            f"model, each one with 2 to 4 Bedrock requests as a rule, {MAX_TURNS} at most."
        )
        evaluation = Evaluation(client, args.agent_log, args.memory_dir, out)
        try:
            for _ in range(args.repeat):
                for case in cases:
                    evaluation.run_case(case)
        except WrongLogError:
            out("Eval stopped: this log is not the one of the agent that answers.")
            return 2
        finally:
            evaluation.forget_everyone()

    total = _report(cases, evaluation, out)
    exit_code = 1 if total["errors"] else 0
    if args.cases is not None:
        out("No result file: only some cases were asked.")
        return exit_code
    result = {
        "format": FORMAT,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": current_commit(),
        "fingerprint": fingerprint(model, cases),
        "model": model,
        "configuration": {
            "route": CHAT_ROUTE,
            "tools": configuration["tools"],
            "repeat": args.repeat,
        },
        "passed": total["passed"],
        "total": total["total"],
        "errors": total["errors"],
        "usage": {name: evaluation.usage[name] for name in USAGE},
        "cases": {
            case_id: {name: count[name] for name in COUNTS}
            for case_id, count in evaluation.cases.items()
        },
    }
    write_result(args.result, result)
    out(f"Result written to {args.result}")
    return exit_code


def _only(ids: str, cases: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The cases named in "i01,p04", in the order of the dataset."""
    chosen = {case_id.strip() for case_id in ids.split(",")}
    unknown = chosen - {case["id"] for case in cases}
    if unknown:
        raise ValueError(f"no case {', '.join(map(repr, sorted(unknown)))} in the dataset.")
    for before, case in pairwise(cases):
        if case["id"] in chosen and case.get("continues_previous") and before["id"] not in chosen:
            raise ValueError(
                f"{case['id']} continues the conversation of {before['id']}: ask both."
            )
    return [case for case in cases if case["id"] in chosen]


def _account(case: Case) -> str:
    """The role of the seeded account that asks; most questions come from an observer."""
    return str(case.get("account", "OBSERVER"))


def _why_not(
    configuration: Mapping[str, Any], memory_dir: Path, cases: Sequence[Case]
) -> str | None:
    """What must be right before anything is erased or paid."""
    if not configuration:
        return "the log has no 'fleet agent ready' line."
    if memory_dir.resolve() == Path(DEFAULT_MEMORY_DIR).resolve():
        return f"{memory_dir} holds the real conversations of the dashboard's agent."
    if Path(configuration.get("memory_dir", "")) != memory_dir.resolve():
        return (
            f"it would erase conversations in {memory_dir}, which is not the agent's memory. "
            f"Start the agent with FLEET_AGENT_MEMORY_DIR={memory_dir.as_posix()}."
        )
    missing = missing_from(configuration)
    if missing:
        return f"the agent runs without {', '.join(missing)}."
    if not all(password_of(_account(case)) for case in cases):
        # Names no variable: anything derived from a password is treated as sensitive.
        return "the password variable of a test account is not set."
    return None


def _report(cases: Sequence[Case], evaluation: Evaluation, out: Print) -> Counter[str]:
    """The counts per case, per group and in all. Returns the last ones."""
    groups: dict[str, Counter[str]] = {}
    total: Counter[str] = Counter()
    out("")
    for case in cases:
        count = evaluation.cases[case["id"]]
        groups.setdefault(group_of(case), Counter()).update(count)
        total.update(count)
        flaky = " (not always)" if 0 < count["passed"] < count["total"] else ""
        out(f"{case['id']} {count['passed']}/{count['total']}{flaky}")
    out("")
    for name, count in [*groups.items(), ("All", total)]:
        out(f"{name}: {count['passed']}/{count['total']}")
    out(f"Without an answer (counted as not passed): {total['errors']}")
    out(f"In the language of the question (not graded): {total['right_language']}/{total['total']}")
    out(f"In plain text, without Markdown (not graded): {total['plain_text']}/{total['total']}")
    out(f"Refusals replaced because the model promised the action: {total['replaced']}")
    out(f"Usage: {dict(evaluation.usage)}")
    return total
