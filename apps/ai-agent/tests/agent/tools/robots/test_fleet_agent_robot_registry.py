"""The registry tool: it follows the pages of the backend, and stops at its limit."""

import json

import httpx
import pytest
from fleet_agent_fakes import (
    FakeBackend,
    ScriptedModel,
    final_answer,
    registered_robot,
    run_agent,
    tool_call,
)


@pytest.mark.parametrize(("pages", "pages_read"), [(1, 1), (4, 4), (5, 4)])
def test_the_registry_is_read_page_by_page_up_to_four(pages: int, pages_read: int) -> None:
    cursors: list[str | None] = []

    def one_robot_per_page(request: httpx.Request) -> httpx.Response:
        cursors.append(request.url.params.get("cursor"))
        page = len(cursors)
        next_cursor = f"page-{page + 1}" if page < pages else None
        items = [registered_robot(f"rbt-sim-amr-000{page}")]
        return httpx.Response(200, json={"items": items, "next_cursor": next_cursor})

    backend = FakeBackend()
    backend.transport = httpx.MockTransport(one_robot_per_page)
    model = ScriptedModel([tool_call("list_registered_robots")], [final_answer("ok")])
    run_agent(model, backend)

    assert cursors == [None, "page-2", "page-3", "page-4"][:pages_read]
    data = json.loads(model.tool_results()[0].split("\n")[1])
    assert data["robots_total"] == pages_read
    assert data.get("more_robots_not_listed", False) is (pages > pages_read)
