"""What the eval reads in an answer: a misread sentence becomes a line of these lists."""

import pytest

from robofleet_fleet_agent.evals.read_answer import is_plain_text, mentions_date


def test_dates_in_several_forms() -> None:
    assert mentions_date("on Dec. 5th", "2026-12-05")
    assert mentions_date("le 05 décembre", "2026-12-05")
    assert not mentions_date("on December 15", "2026-12-05")


@pytest.mark.parametrize(
    ("answer", "plain"),
    [
        ("Robot 3 is at 64.0 %, x = -5.0 m - fictional data.\nRobot 4 is charging.", True),
        ("Here is robot 2:\n\n**Live State:**", False),
        ("The data:\n- Battery: 94.3 %", False),
        ("The data:\n  • Battery: 94.3 %", False),
        ("# Robot 2", False),
        ("The status is `MOVING`.", False),
        ("| robot | battery |", False),
    ],
)
def test_markdown_is_not_plain_text(answer: str, plain: bool) -> None:
    assert is_plain_text(answer) is plain
