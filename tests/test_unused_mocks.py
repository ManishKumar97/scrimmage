"""Tests of what the report says about a mock that no run used."""

import io
from collections.abc import Callable

import pytest

from conftest import ACME, Project
from fakes.openai_server import FakeOpenAI
from report_cases import AGENT, FAULT, FOLDER, GOOD, SORRY, FakeRunner, load
from report_cases import run as make_result
from scrimmage import plan
from scrimmage.runner import build_report, print_report

AGENT_WITHOUT_TOOLS_LIST = AGENT.replace(
    'tools    = ["acme.tools:get_order", "acme.tools:get_stock"]\n', ""
)
TEST = """
[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]
"""
TOOL_MOCK = '[[test.mock]]\ncall = "tool:get_order"\nreturns = "shipped"\n'
ORDER_1_MOCK = TOOL_MOCK + 'args = {order_id = "1"}\n'
ORDER_2_MOCK = TOOL_MOCK + 'args = {order_id = "2"}\n'
RECORDED_MOCK = ORDER_1_MOCK + "recorded = true\n"
WEB_MOCK = '[[test.mock]]\ncall = "http:inventory.acme.internal"\njson = {count = 12}\n'
MCP_MOCK = '[[test.mock]]\ncall = "mcp:docs/search"\nreturns = "x"\n'
NEVER_CALLED = "no call to get_order reached the gate in any run of test 'order-status'"


def report_on(
    settings: str, used_mocks: set[int], tools_seen: list[str] | None = None
) -> tuple[int, list[tuple[str, str]]]:
    """Report on three good runs. Return the exit code and each message with its kind."""
    config = load(settings)
    (row,) = plan.rows(config)
    results = [make_result(row, n, mocked=used_mocks) for n in range(3)]
    report = build_report(config, results, FOLDER, FakeRunner(tools_seen=tools_seen))  # type: ignore[arg-type]
    return print_report(report, io.StringIO()), report.every_message


@pytest.mark.parametrize(
    ("mocks", "used_mocks", "kind", "text", "exit_code"),
    [
        pytest.param(TOOL_MOCK, set(), "notes", NEVER_CALLED, 0, id="tool"),
        pytest.param(
            ORDER_1_MOCK + ORDER_2_MOCK,
            {1},
            "notes",
            "called with other arguments",
            0,
            id="other_arguments",
        ),
        pytest.param(
            TOOL_MOCK + TOOL_MOCK,
            {0},
            "notes",
            "an earlier mock on get_order answers every call",
            0,
            id="second_mock",
        ),
        pytest.param(
            RECORDED_MOCK, set(), "notes", "recorded mock on tool:get_order with", 0, id="recorded"
        ),
        # Nothing checks the name in a web or MCP mock, so it may be misspelled.
        pytest.param(
            WEB_MOCK,
            set(),
            "mistakes",
            "no request matched the mock on http:inventory.acme.internal",
            2,
            id="web",
        ),
        pytest.param(
            MCP_MOCK,
            set(),
            "mistakes",
            "no call matched the mock on mcp:docs/search",
            2,
            id="mcp",
        ),
    ],
)
def test_each_kind_of_unused_mock_gets_exactly_one_line(
    mocks: str, used_mocks: set[int], kind: str, text: str, exit_code: int
) -> None:
    code, messages = report_on(AGENT + TEST + mocks, used_mocks)
    assert [found for found, message in messages if text in message] == [kind]
    assert code == exit_code


def test_an_unused_tool_mock_is_a_note_without_a_tools_list() -> None:
    settings = AGENT_WITHOUT_TOOLS_LIST + TEST + TOOL_MOCK
    code, messages = report_on(settings, set(), tools_seen=["get_order", "get_stock"])
    assert [kind for kind, message in messages if NEVER_CALLED in message] == ["notes"]
    assert code == 0

    # No run reported the agent's tools, so the mock's name may be misspelled.
    code, messages = report_on(settings, set(), tools_seen=None)
    assert not any(NEVER_CALLED in message for _, message in messages)
    assert code == 2


def test_a_mock_used_only_in_a_fault_row_is_not_unused() -> None:
    config = load(AGENT + TEST + TOOL_MOCK + FAULT)
    baseline, fault_row = plan.rows(config)
    results = [
        make_result(baseline, 0, answer=GOOD, mocked=set()),
        make_result(fault_row, 0, answer=SORRY, mocked={0}),
    ]
    report = build_report(config, results, FOLDER)
    assert not any("mock was not used" in message for _, message in report.every_message)


@pytest.mark.slow
def test_an_unused_tool_mock_is_a_note_end_to_end(
    project: Project, fake_openai: Callable[[list[str]], FakeOpenAI]
) -> None:
    unused_mock = '\n[[test.mock]]\ncall = "tool:refund_order"\nreturns = "refunded"\n'
    project.toml.write_text(project.toml.read_text() + unused_mock)
    result = project.test(fake_openai(ACME))
    assert result.code == 0
    assert (
        "no call to refund_order reached the gate in any run of test 'order-status', so its "
        "mock was not used: the agent did not call it, or called it past the gate"
    ) in " ".join(result.out.split())
