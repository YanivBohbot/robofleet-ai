"""The context manager given to each agent."""

from strands.context_manager import ContextManager

from robofleet_fleet_agent.context.conversation import build_context_manager


def test_each_agent_gets_its_own_context_manager_without_an_archive() -> None:
    # What it keeps and drops: `test_fleet_agent_context_manager.py`.
    first, second = build_context_manager(), build_context_manager()
    assert isinstance(first, ContextManager)
    assert first is not second
    assert first.archive is None
