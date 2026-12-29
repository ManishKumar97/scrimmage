"""Tests of recorded mocks, and of mocks that answer only the arguments they name."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import config_cases
from conftest import ACME, EXAMPLE_FAULT, Project, Result
from fakes.openai_server import FakeOpenAI
from report_cases import AGENT, TEST, load
from report_cases import run as make_result
from scrimmage import config, plan, state, tool_gate
from scrimmage.errors import ScrimmageRefused
from scrimmage.runner import unused_mocks

StartFake = Callable[[list[str]], FakeOpenAI]

# The mocks and the real entry in the example's scrimmage.toml
ORDER_MOCK = '[[test.mock]]\ncall    = "tool:get_order"\nreturns = "shipped, Oct 30"\n'
STOCK_MOCK = 'returns = {sku = "SKU-42", count = 12}\n'
REAL = 'real     = ["tool:check_inventory"]'


def recorded_order(order_id: str) -> str:
    return ORDER_MOCK + f'recorded = true\nargs = {{order_id = "{order_id}"}}\n'


def order_actions(result: Result) -> list[object]:
    """What Scrimmage did with each get_order call."""
    lines = [line for run in result.records() for line in run]
    return [line["action"] for line in lines if line.get("call") == "tool:get_order"]


@pytest.mark.slow
def test_a_recorded_mock_no_run_used_is_a_note_and_the_test_passes(
    project: Project, fake_openai: StartFake
) -> None:
    web_mock = (
        '[[test.mock]]\ncall = "http:inventory.acme.internal"\nrecorded = true\n'
        'method = "GET"\npath = "/stock/SKU-42"\njson = {count = 12}\n'
    )
    project.edit(EXAMPLE_FAULT, "")
    project.edit(ORDER_MOCK, recorded_order("1234") + recorded_order("5678") + web_mock)
    result = project.test(fake_openai(ACME))
    assert result.code == 0
    assert order_actions(result) == ["mock"] * 3
    assert (
        "note: in test 'order-status' the recorded mock on tool:get_order with "
        '{"order_id": "5678"} was not used; this run did not make that call'
    ) in result.out
    assert (
        "the recorded mock on http:inventory.acme.internal GET /stock/SKU-42 was not used"
    ) in result.out


@pytest.mark.slow
def test_a_call_with_other_arguments_runs_for_real_and_the_report_says_so(
    project: Project, fake_openai: StartFake
) -> None:
    project.edit(EXAMPLE_FAULT, "")
    project.edit(ORDER_MOCK, recorded_order("5678"))
    project.edit(STOCK_MOCK, STOCK_MOCK + 'args = {sku = "SKU-99"}\n')
    project.edit(REAL, 'real = ["tool:get_order", "tool:get_stock"]')
    result = project.test(fake_openai(ACME))
    assert result.code != 2  # an unused mock is not a mistake in the test
    assert order_actions(result) == ["real"] * 3
    assert 'warning: tool:get_order with {"order_id": "1234"} matched no mock' in result.out
    assert (
        'the recorded mock on tool:get_order with {"order_id": "5678"} was not used; '
        "a call with other arguments missed it; see the warning"
    ) in result.out
    assert (
        "note: in test 'order-status' the mock on tool:get_stock with "
        '{"sku": "SKU-99"} was not used; the tool was called with other arguments'
    ) in result.out


@pytest.mark.parametrize(
    ("args", "shown"),
    [
        ("", ""),
        (f'args = {{q = "{"a" * 300}"}}', f' with {{"q": "{"a" * 193}...'),
        (f'args = {{q = "sk-{"a" * 20}"}}', ' with {"q": "[secret removed]"}'),
    ],
    ids=["no_arguments", "long_arguments", "a_secret"],
)
def test_a_note_names_a_recorded_mock_by_its_arguments(args: str, shown: str) -> None:
    mock = f'[[test.mock]]\ncall = "tool:get_order"\nrecorded = true\nreturns = "x"\n{args}\n'
    settings = load(AGENT + TEST + mock)
    (row,) = plan.rows(settings)
    _, _, (note,) = unused_mocks(settings, [make_result(row, 0)])
    assert f"the recorded mock on tool:get_order{shown} was not used" in note


def test_an_unused_mcp_mock_with_args_is_a_mistake_unless_no_run_worked() -> None:
    mock = '\n[[test.mock]]\ncall = "mcp:docs/search"\nargs = {q = "a"}\nreturns = "x"\n'
    settings = load(AGENT + TEST + mock)
    (row,) = plan.rows(settings)
    notes, mistakes, recorded = unused_mocks(settings, [make_result(row, 0)])
    assert (notes, recorded) == ([], [])
    assert len(mistakes) == 1
    assert "no call matched the mock on mcp:docs/search" in mistakes[0]

    failed = make_result(row, 0, "infrastructure error", None, mocked=set())
    assert unused_mocks(settings, [failed]) == ([], [], [])


# A mock that names order 1234, on a tool that moves money


class Lines:
    """Keeps the record lines of a run in a list."""

    def __init__(self) -> None:
        self.lines: list[dict[str, object]] = []

    def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
        self.lines.append(line)
        return True

    def actions(self) -> list[object]:
        return [line["action"] for line in self.lines]


@pytest.fixture
def lines() -> Iterator[Lines]:
    yield Lines()
    state.install(None)


class Shop:
    """The team's real tools."""

    def __init__(self) -> None:
        self.refunded: list[str] = []

    def refund_order(self, order_id: str) -> str:
        self.refunded.append(order_id)
        return "refunded for real"

    def get_stock(self, sku: str) -> str:
        return f"{sku}: 12 in stock"


def start_run(lines: Lines, tmp_path: Path, real: tuple[str, ...]) -> None:
    """Start a run with a refund mock, read from scrimmage.toml as a team writes it."""
    path = tmp_path / "scrimmage.toml"
    path.write_text(
        config_cases.mock(
            'call = "tool:refund_order"\nreturns = "refunded 1234"\nargs = {order_id = "1234"}\n'
        )
    )
    mocks = config.load(path).tests[0].mocks
    run_plan = plan.Plan("run-1", "t", "baseline", mocks, (), (), real, 60.0)
    state.install(state.RunState(run_plan, lines, []))


def test_a_refund_of_another_order_is_refused_and_never_runs(tmp_path: Path, lines: Lines) -> None:
    start_run(lines, tmp_path, real=())
    shop = Shop()
    refund = tool_gate.gate(shop.refund_order, "refund_order")
    assert refund("1234") == "refunded 1234"
    with pytest.raises(ScrimmageRefused, match="none matches this call's arguments"):
        refund("5678")
    assert shop.refunded == []
    assert lines.actions() == ["mock", "refused"]


def test_a_miss_under_a_wildcard_is_refused_and_never_runs(tmp_path: Path, lines: Lines) -> None:
    start_run(lines, tmp_path, real=("tool:*",))
    shop = Shop()
    # A tool with no mock is not a miss, so the wildcard lets it run.
    assert tool_gate.gate(shop.get_stock, "get_stock")("SKU-42") == "SKU-42: 12 in stock"
    assert "mock_miss" not in lines.lines[0]
    with pytest.raises(ScrimmageRefused):
        tool_gate.gate(shop.refund_order, "refund_order")("5678")
    assert shop.refunded == []
    assert lines.actions() == ["real", "refused"]


def test_a_miss_runs_for_real_when_the_tool_is_listed_by_name(tmp_path: Path, lines: Lines) -> None:
    start_run(lines, tmp_path, real=("tool:refund_order",))
    shop = Shop()
    assert tool_gate.gate(shop.refund_order, "refund_order")("5678") == "refunded for real"
    assert shop.refunded == ["5678"]
