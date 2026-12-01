"""A call that costs more than its hold is counted at its real cost, and is named."""

import asyncio
import io
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

import httpx2
import pytest

from report_cases import CASES, FOLDER, FakeLedger, FakeRunner
from scrimmage import http_gate, state
from scrimmage.budget import Ledger, Overshoot
from scrimmage.client import ControlClient, Sender
from scrimmage.control import ControlServer
from scrimmage.errors import ScrimmageRefused
from scrimmage.outcomes import WARNINGS
from scrimmage.records import RecordStore
from scrimmage.runner import (
    Report,
    build_report,
    overshoot_line,
    print_report,
    report_json,
)
from test_http_gate import make_plan

TOKEN = "e" * 64
LIMIT = 0.06
WROTE = 8000  # output tokens a reply bills: far above any hold below


class Shape(NamedTuple):
    url: str
    body: dict[str, Any]
    reply: dict[str, Any]
    label: str


CHAT = Shape(
    "https://api.openai.com/v1/chat/completions",
    {"model": "gpt-4.1", "messages": [{"role": "user", "content": "hi"}]},
    {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": WROTE}},
    "model:openai",
)
RESPONSES = Shape(
    "https://api.openai.com/v1/responses",
    {"model": "gpt-4.1", "input": "hi"},
    {"output": [], "usage": {"input_tokens": 10, "output_tokens": WROTE}},
    "model:openai",
)
ANTHROPIC = Shape(
    "https://api.anthropic.com/v1/messages",
    {
        "model": "claude-sonnet-4-5",
        "max_tokens": 16,
        "messages": [{"role": "user", "content": "hi"}],
    },
    {"content": [], "usage": {"input_tokens": 10, "output_tokens": WROTE}},
    "model:anthropic",
)
SHAPES = pytest.mark.parametrize("shape", [CHAT, RESPONSES, ANTHROPIC], ids=lambda s: s.url[8:])


class Stack:
    """The real ledger, control server and client, the sender thread never started: the next
    reserve carries the last call's settle, as in a program that makes one call at a time."""

    def __init__(self, tmp_path: Path, shape: Shape) -> None:
        self.ledger = Ledger(LIMIT)
        self.holds: list[float] = []
        reserve = self.ledger.reserve

        def watch(usd: float, *rest: Any) -> Any:
            self.holds.append(usd)
            return reserve(usd, *rest)

        self.ledger.reserve = watch  # type: ignore[method-assign]
        self.sent: list[httpx2.Request] = []
        self.control = ControlServer(TOKEN, RecordStore(tmp_path / "r"), ledger=self.ledger)
        self.control.start()
        self.control.open_run("run-1", "baseline", {"v": 1})
        self.client = ControlClient(self.control.url, TOKEN)
        self.sender = Sender(self.client, "run-1")
        run = state.RunState(
            make_plan(budget=LIMIT, reserve_output_tokens=64),
            self.sender,
            [],
        )
        state.install(run)
        http_gate.patch(
            httpx2, http_gate.Context(run, self.client, self.sender, list[str]().append)
        )
        self.shape = shape

        def answer(request: httpx2.Request) -> httpx2.Response:
            self.sent.append(request)
            return httpx2.Response(200, json=shape.reply)

        self.transport = httpx2.MockTransport(answer)

    def stop(self) -> None:
        self.control.stop()
        state.install(None)


@pytest.fixture
def stack_for(tmp_path: Path) -> Iterator[Callable[[Shape], Stack]]:
    made: list[Stack] = []

    def build(shape: Shape) -> Stack:
        made.append(Stack(tmp_path, shape))
        return made[-1]

    yield build
    for stack in made:
        stack.stop()


def check(stack: Stack) -> None:
    """The first call cost more than it held, and the ledger names it."""
    spent = stack.ledger.spent
    (over,) = stack.ledger.overshot()
    assert over.run == "run-1" and over.label == stack.shape.label
    assert over.usd == pytest.approx(spent) and spent > LIMIT / 2
    assert 0 < over.held < over.usd
    assert f"${over.usd:.4f}" in overshoot_line(over)


@SHAPES
def test_a_sync_reply_above_its_hold_is_named(
    stack_for: Callable[[Shape], Stack], shape: Shape
) -> None:
    stack = stack_for(shape)
    with httpx2.Client(transport=stack.transport) as http:
        assert http.post(shape.url, json=shape.body).status_code == 200
        with pytest.raises(ScrimmageRefused):  # its cost is counted before the next hold
            http.post(shape.url, json=shape.body)
    check(stack)


@SHAPES
def test_an_async_reply_above_its_hold_is_named(
    stack_for: Callable[[Shape], Stack], shape: Shape
) -> None:
    stack = stack_for(shape)

    async def run() -> None:
        async with httpx2.AsyncClient(transport=stack.transport) as http:
            assert (await http.post(shape.url, json=shape.body)).status_code == 200
            with pytest.raises(ScrimmageRefused):
                await http.post(shape.url, json=shape.body)

    asyncio.run(run())
    check(stack)


def test_a_reply_within_its_hold_is_not_an_overshoot() -> None:
    ledger = Ledger(1.0)
    held = ledger.reserve(0.01, "run-1", "model:openai")
    assert isinstance(held, int)
    ledger.settle(held, 0.01 + 1e-12)  # rounding in the prices
    again = ledger.reserve(0.01, "run-1", "model:openai")
    assert isinstance(again, int)
    ledger.settle(again, 0.004)
    assert ledger.overshot() == []


def test_a_settle_that_arrives_twice_names_the_call_once() -> None:
    ledger = Ledger(1.0)
    held = ledger.reserve(0.01, "run-1", "model:openai")
    assert isinstance(held, int)
    ledger.settle(held, 0.5)
    ledger.settle(held, 0.5)
    assert ledger.overshot() == [Overshoot("run-1", "model:openai", 0.01, 0.5)]


def test_the_line_names_the_call_its_hold_and_its_cost() -> None:
    line = overshoot_line(Overshoot("run-3f2a", "model:openai", 0.0328, 0.2301))
    assert line == (
        "run-3f2a: model:openai cost $0.2301 but was held at $0.0328, so $0.1973 was spent "
        "that no check had counted; set max_tokens on the call to bound its output"
    )


def found_with(over: list[Overshoot]) -> Report:
    case = CASES["budget_reached"]()
    case.runner = FakeRunner(stopped_by="budget", ledger=FakeLedger(over=over))
    return build_report(case.config, case.results, FOLDER, case.runner)  # type: ignore[arg-type]


def test_one_call_over_its_hold_is_named_in_the_report_and_its_json() -> None:
    over = [Overshoot("run-a", "model:openai", 0.03, 0.2)]
    found = found_with(over)
    out = io.StringIO()
    print_report(found, out)
    assert overshoot_line(over[0]) in out.getvalue()
    assert report_json(found)["over_hold"] == [
        {"run": "run-a", "call": "model:openai", "held_usd": 0.03, "cost_usd": 0.2},
    ]
    assert overshoot_line(over[0]) in [
        text for kind, text in found.every_message if kind == WARNINGS
    ]


def test_many_calls_over_their_holds_are_one_line_and_every_one_is_in_the_json() -> None:
    over = [Overshoot(f"run-{n}", "model:openai", 0.01, 0.02 + n / 100) for n in range(8)]
    found = found_with(over)
    said = [text for kind, text in found.every_message if kind == WARNINGS]
    (line,) = [text for text in said if "cost more than their holds" in text]
    assert line.startswith("8 model calls cost more than their holds, $0.3600 above them together;")
    assert "the largest, run-7: model:openai, cost $0.0900 against a hold of $0.0100" in line
    assert [o["run"] for o in report_json(found)["over_hold"]] == [f"run-{n}" for n in range(8)]  # type: ignore[attr-defined]


def test_a_test_with_no_overshoot_says_nothing_of_it() -> None:
    found = found_with([])
    assert report_json(found)["over_hold"] == []
    assert not any("was held at" in text for _, text in found.every_message)
