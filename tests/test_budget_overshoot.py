"""A call that costs more than its hold is counted at its real cost, and is named."""

import asyncio
import io
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

import httpx2
import pytest

from report_cases import CASES, FOLDER, FakeRunner
from scrimmage import http_gate, provider_anthropic, provider_openai, state
from scrimmage.budget import Ledger, Overshoot
from scrimmage.client import ControlClient, ControlError, Sender
from scrimmage.control import ControlServer
from scrimmage.errors import ScrimmageRefused
from scrimmage.outcomes import WARNINGS
from scrimmage.records import RecordStore
from scrimmage.runner import (
    Report,
    build_report,
    over_holds,
    overshoot_line,
    print_report,
    report_json,
    unnamed_late,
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

    def __init__(
        self,
        tmp_path: Path,
        shape: Shape,
        output: int | None = None,
        limit: float = LIMIT,
        **plan: Any,
    ) -> None:
        self.ledger = Ledger(limit)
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
        self.lines: list[dict[str, Any]] = []
        put = self.sender.put
        self.sender.put = lambda line, **k: (self.lines.append(line), put(line, **k))[1]  # type: ignore[method-assign]
        run = state.RunState(
            make_plan(budget=limit, reserve_output_tokens=64, max_reply_tokens=output, **plan),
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
def stack_for(tmp_path: Path) -> Iterator[Callable[..., Stack]]:
    made: list[Stack] = []

    def build(shape: Shape, output: int | None = None, **plan: Any) -> Stack:
        made.append(Stack(tmp_path, shape, output, **plan))
        return made[-1]

    yield build
    for stack in made:
        stack.stop()


def model_lines(stack: Stack) -> list[dict[str, Any]]:
    return [x for x in stack.lines if x.get("kind") == "model"]


def check(stack: Stack) -> None:
    """The first call cost more than it held and its line says so; the second was refused for
    the money spent, not for calls in flight."""
    spent = stack.ledger.spent
    first, second = model_lines(stack)
    assert second["action"] == "refused" and second["reason"] == "budget"
    assert "the test's budget cannot cover this call" in str(second["error"])
    (over,) = over_holds([first])
    assert over.run == "run-1" and over.label == stack.shape.label and over.seq == 1
    assert over.usd == pytest.approx(spent) and spent > LIMIT / 2
    assert 0 < over.held < over.usd
    assert over.held == pytest.approx(stack.holds[0], abs=1e-8)
    assert f"${over.usd:.4f}" in overshoot_line(over) and "(call 1)" in overshoot_line(over)


@SHAPES
def test_a_sync_reply_above_its_hold_is_named(
    stack_for: Callable[..., Stack], shape: Shape
) -> None:
    stack = stack_for(shape)
    with httpx2.Client(transport=stack.transport) as http:
        assert http.post(shape.url, json=shape.body).status_code == 200
        with pytest.raises(ScrimmageRefused):  # its cost is counted before the next hold
            http.post(shape.url, json=shape.body)
    check(stack)


@SHAPES
def test_an_async_reply_above_its_hold_is_named(
    stack_for: Callable[..., Stack], shape: Shape
) -> None:
    stack = stack_for(shape)

    async def run() -> None:
        async with httpx2.AsyncClient(transport=stack.transport) as http:
            assert (await http.post(shape.url, json=shape.body)).status_code == 200
            with pytest.raises(ScrimmageRefused):
                await http.post(shape.url, json=shape.body)

    asyncio.run(run())
    check(stack)


def test_a_reply_within_its_hold_has_no_overshoot_on_its_line(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(
        Shape(
            CHAT.url,
            {**CHAT.body, "max_tokens": 1000},
            {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}},
            CHAT.label,
        )
    )
    with httpx2.Client(transport=stack.transport) as http:
        http.post(CHAT.url, json={**CHAT.body, "max_tokens": 1000})
        http.post(CHAT.url, json={**CHAT.body, "max_tokens": 1000})
    assert all("held_usd" not in line for line in model_lines(stack))
    assert over_holds(model_lines(stack)) == []


def test_over_holds_reads_the_lines_that_carry_a_hold() -> None:
    lines: list[dict[str, object]] = [
        {"run": "run-1", "call": "model:openai", "seq": 2, "held_usd": 0.01, "cost_usd": 0.5},
        {"run": "run-1", "call": "model:openai", "seq": 3, "cost_usd": 0.5},
        {"run": "run-1", "call": "model:openai", "seq": 4, "held_usd": 0.01, "cost_usd": None},
    ]
    assert over_holds(lines) == [Overshoot("run-1", "model:openai", 2, 0.01, 0.5)]


def test_the_line_names_the_call_its_hold_and_its_cost() -> None:
    line = overshoot_line(Overshoot("run-3f2a", "model:openai", 7, 0.0328, 0.2301))
    assert line == (
        "run-3f2a: model:openai (call 7) cost $0.2301 but was held at $0.0328, "
        "so $0.1973 was spent that no check had counted; set max_tokens on the call, "
        "or [agent] max_reply_tokens to limit every call"
    )


def found_with(over: list[Overshoot]) -> Report:
    case = CASES["budget_reached"]()
    case.results[0].over_hold = over
    case.runner = FakeRunner(stopped_by="budget")
    return build_report(case.config, case.results, FOLDER, case.runner)  # type: ignore[arg-type]


def test_one_call_over_its_hold_is_named_in_the_report_and_its_json() -> None:
    over = [Overshoot("run-a", "model:openai", 4, 0.03, 0.2)]
    found = found_with(over)
    out = io.StringIO()
    print_report(found, out)
    assert overshoot_line(over[0]) in out.getvalue()
    assert report_json(found)["over_hold"] == [
        {"run": "run-a", "call": "model:openai", "seq": 4, "held_usd": 0.03, "cost_usd": 0.2},
    ]
    assert overshoot_line(over[0]) in [
        text for kind, text in found.every_message if kind == WARNINGS
    ]


def test_many_calls_over_their_holds_are_one_line_and_every_one_is_in_the_json() -> None:
    over = [Overshoot(f"run-{n}", "model:openai", n + 1, 0.01, 0.02 + n / 100) for n in range(8)]
    found = found_with(over)
    said = [text for kind, text in found.every_message if kind == WARNINGS]
    (line,) = [text for text in said if "cost more than their holds" in text]
    assert line.startswith("8 model calls cost more than their holds, $0.3600 above them together;")
    assert "the largest, run-7 call 8: model:openai, cost $0.0900 against a hold of $0.0100" in line
    assert [o["run"] for o in report_json(found)["over_hold"]] == [f"run-{n}" for n in range(8)]  # type: ignore[attr-defined]


def test_a_test_with_no_overshoot_says_nothing_of_it() -> None:
    found = found_with([])
    assert report_json(found)["over_hold"] == []
    assert not any("was held at" in text for _, text in found.every_message)


# The two opposite real cases: a call with no limit, whose reply can write past its hold, and a
# call whose own limit is far above what it writes, whose hold no small cap can fit.
HUGE = {**ANTHROPIC.body, "max_tokens": 128000}
OUTPUT = 100  # [agent] max_reply_tokens in the tests below


def body_of(request: httpx2.Request) -> dict[str, Any]:
    return json.loads(request.content)  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    ("shape", "key"),
    [(CHAT, "max_completion_tokens"), (RESPONSES, "max_output_tokens")],
    ids=["chat", "responses"],
)
def test_a_call_with_no_limit_is_sent_with_one_and_held_at_it(
    stack_for: Callable[..., Stack], shape: Shape, key: str
) -> None:
    stack = stack_for(shape, OUTPUT)
    with httpx2.Client(transport=stack.transport) as http:
        http.post(shape.url, json=shape.body)
    (request,) = stack.sent
    assert body_of(request) == {**shape.body, key: OUTPUT}
    assert int(request.headers["content-length"]) == len(request.content)
    hold = (10 * 2.00 + OUTPUT * 8.00) / 1e6  # gpt-4.1, input at the estimate below
    assert stack.holds[0] == pytest.approx(hold, rel=0.5) and stack.holds[0] < 0.002


def test_the_same_call_without_the_setting_is_sent_as_it_was(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(CHAT)
    with httpx2.Client(transport=stack.transport) as http:
        http.post(CHAT.url, json=CHAT.body)
    assert body_of(stack.sent[0]) == CHAT.body


def test_an_async_call_with_no_limit_is_sent_with_one(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(CHAT, OUTPUT)

    async def run() -> None:
        async with httpx2.AsyncClient(transport=stack.transport) as http:
            await http.post(CHAT.url, json=CHAT.body)

    asyncio.run(run())
    assert body_of(stack.sent[0])["max_completion_tokens"] == OUTPUT


def test_a_huge_limit_without_the_setting_cannot_fit_a_small_cap(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(Shape(ANTHROPIC.url, HUGE, ANTHROPIC.reply, ANTHROPIC.label))
    with httpx2.Client(transport=stack.transport) as http, pytest.raises(ScrimmageRefused):
        http.post(ANTHROPIC.url, json=HUGE)  # held at 128000 tokens: $1.92, above the cap
    assert stack.sent == []


def test_a_huge_limit_is_lowered_so_a_small_cap_can_start_the_call(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(Shape(ANTHROPIC.url, HUGE, ANTHROPIC.reply, ANTHROPIC.label), OUTPUT)
    with httpx2.Client(transport=stack.transport) as http:
        assert http.post(ANTHROPIC.url, json=HUGE).status_code == 200
    assert body_of(stack.sent[0]) == {**HUGE, "max_tokens": OUTPUT}


def test_a_limit_already_below_the_setting_is_left_alone(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(ANTHROPIC, OUTPUT)  # max_tokens 16
    with httpx2.Client(transport=stack.transport) as http:
        http.post(ANTHROPIC.url, json=ANTHROPIC.body)
    assert body_of(stack.sent[0]) == ANTHROPIC.body


def test_the_limited_call_is_marked_on_its_line(stack_for: Callable[..., Stack]) -> None:
    stack = stack_for(CHAT, OUTPUT)
    lines: list[dict[str, Any]] = []
    put = stack.sender.put
    stack.sender.put = lambda line, **k: (lines.append(line), put(line, **k))[1]  # type: ignore[method-assign]
    with httpx2.Client(transport=stack.transport) as http:
        http.post(CHAT.url, json=CHAT.body)
    assert [line.get("output_limited") for line in lines if line.get("kind") == "model"] == [OUTPUT]


def test_with_the_setting_the_sum_of_costs_cannot_pass_the_cap(
    stack_for: Callable[..., Stack],
) -> None:
    """Each reply is held at OUTPUT tokens and a real provider stops there, so calls made at
    once never settle above their holds. Here the fake writes only what the limit allows."""
    stack = stack_for(CHAT, OUTPUT)
    reply = {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": OUTPUT}}
    stack.transport = httpx2.MockTransport(lambda _: httpx2.Response(200, json=reply))
    made = 0
    with httpx2.Client(transport=stack.transport) as http:
        for _ in range(500):
            try:
                http.post(CHAT.url, json=CHAT.body)
            except ScrimmageRefused:
                break
            made += 1
    assert made and over_holds(model_lines(stack)) == [] and stack.ledger.spent <= LIMIT


def test_a_valid_limit_above_the_setting_is_lowered_in_its_own_key() -> None:
    chat = "/v1/chat/completions"
    base = {"model": "m", "n": 2, "temperature": 0.1}
    body = provider_openai.limit_output(json.dumps({**base, "max_tokens": 9000}).encode(), chat, 50)
    assert body is not None and json.loads(body) == {**base, "max_tokens": 50}
    assert provider_anthropic.limit_output(b'{"max_tokens": 51}', "/v1/messages", 50) == (
        b'{"max_tokens":50}'
    )


@pytest.mark.parametrize("bad", [0, -1, "9000", None, True, 1.5])
def test_a_limit_that_is_no_valid_count_is_the_agents_own_and_is_left_alone(bad: object) -> None:
    for key in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
        body = json.dumps({"model": "m", key: bad}).encode()
        assert provider_openai.limit_output(body, "/v1/chat/completions", 50) is None
    body = json.dumps({"model": "m", "max_tokens": bad}).encode()
    assert provider_anthropic.limit_output(body, "/v1/messages", 50) is None


def test_other_bodies_and_paths_are_left_alone() -> None:
    chat = "/v1/chat/completions"
    lower = provider_openai.limit_output
    assert lower(json.dumps({"model": "m", "max_completion_tokens": 50}).encode(), chat, 50) is None
    assert lower(b"not json", chat, 50) is None
    assert lower(b'{"model": "m"}', "/v1/embeddings", 50) is None  # no output to limit
    assert provider_anthropic.limit_output(b'{"model": "m"}', "/v1/messages", 50) is None


SURROGATE = b'{"model": "gpt-4.1", "messages": [{"content": "\\ud800"}]'
BIG = b'{"model": "gpt-4.1", "temperature": 1e400'


@pytest.mark.parametrize("body", [SURROGATE, BIG])
def test_a_body_that_cannot_be_written_again_is_sent_as_it_is(body: bytes) -> None:
    assert provider_openai.limit_output(body + b"}", "/v1/chat/completions", 50) is None
    wide = body + b', "max_tokens": 9000}'
    assert provider_anthropic.limit_output(wide, "/v1/messages", 50) is None


@pytest.mark.parametrize("body", [SURROGATE, BIG])
def test_such_a_call_reaches_the_provider_unchanged_and_does_not_raise(
    stack_for: Callable[..., Stack], body: bytes
) -> None:
    stack = stack_for(CHAT, OUTPUT)
    with httpx2.Client(transport=stack.transport) as http:
        assert http.post(CHAT.url, content=body + b"}").status_code == 200
    assert stack.sent[0].content == body + b"}"
    assert "output_limited" not in model_lines(stack)[0]


def test_a_thinking_budget_at_or_above_the_lowered_limit_is_refused_before_it_is_sent(
    stack_for: Callable[..., Stack],
) -> None:
    thinking = {**HUGE, "thinking": {"type": "enabled", "budget_tokens": 1000}}
    stack = stack_for(Shape(ANTHROPIC.url, thinking, ANTHROPIC.reply, ANTHROPIC.label), OUTPUT)
    with (
        httpx2.Client(transport=stack.transport) as http,
        pytest.raises(ScrimmageRefused) as refused,
    ):
        http.post(ANTHROPIC.url, json=thinking)
    assert stack.sent == []
    said = str(refused.value)
    assert "1000" in said and f"({OUTPUT})" in said and "max_reply_tokens" in said
    (line,) = model_lines(stack)
    assert line["action"] == "refused" and line["reason"] == "output_limit"


def test_a_thinking_budget_below_the_lowered_limit_is_sent_with_the_new_limit(
    stack_for: Callable[..., Stack],
) -> None:
    thinking = {**HUGE, "thinking": {"type": "enabled", "budget_tokens": OUTPUT - 1}}
    stack = stack_for(Shape(ANTHROPIC.url, thinking, ANTHROPIC.reply, ANTHROPIC.label), OUTPUT)
    with httpx2.Client(transport=stack.transport) as http:
        http.post(ANTHROPIC.url, json=thinking)
    assert body_of(stack.sent[0])["max_tokens"] == OUTPUT


def test_the_line_keeps_the_request_as_the_agent_sent_it(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(Shape(ANTHROPIC.url, HUGE, ANTHROPIC.reply, ANTHROPIC.label), OUTPUT)
    with httpx2.Client(transport=stack.transport) as http:
        http.post(ANTHROPIC.url, json=HUGE)
    (line,) = model_lines(stack)
    assert line["output_limited"] == OUTPUT
    assert '"max_tokens":128000' in line["args"]["preview"].replace(" ", "")
    assert body_of(stack.sent[0])["max_tokens"] == OUTPUT


def test_the_report_counts_the_calls_whose_limit_was_set() -> None:
    case = CASES["budget_reached"]()
    object.__setattr__(case.config.agent, "max_reply_tokens", 100)
    case.results[0].output_limited = 3
    found = build_report(case.config, case.results, FOLDER, case.runner)  # type: ignore[arg-type]
    said = [text for kind, text in found.every_message if kind == WARNINGS]
    assert (
        "3 model calls had the output limit set or lowered to 100 tokens by "
        "[agent] max_reply_tokens, so a reply can end there"
    ) in said


def late_call(stack: Stack) -> None:
    """The probe: a call in flight, its run closes, then its reply finishes. The settle reaches
    the ledger with the run's next request, which the closed run refuses."""
    closed = httpx2.MockTransport(
        lambda _: (stack.control.close_run("run-1"), httpx2.Response(200, json=stack.shape.reply))[
            1
        ]
    )
    with httpx2.Client(transport=closed) as http:
        assert http.post(stack.shape.url, json=stack.shape.body).status_code == 200
    with pytest.raises(ControlError):
        stack.client.reserve("run-1", 0.001)


def test_a_call_that_finishes_after_its_run_closed_is_kept_by_the_ledger(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(CHAT)
    late_call(stack)
    (late,) = stack.ledger.late()
    assert late.late and late.run == "run-1" and late.label == "model:openai"
    assert late.usd == pytest.approx(stack.ledger.spent) and 0 < late.held < late.usd


def test_a_late_overshoot_with_no_line_is_in_the_report_the_total_and_the_json(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(CHAT)
    late_call(stack)
    case = CASES["budget_reached"]()
    case.runner = FakeRunner(stopped_by="budget", ledger=stack.ledger)  # type: ignore[arg-type]
    before = build_report(case.config, case.results, FOLDER, FakeRunner(stopped_by="budget"))  # type: ignore[arg-type]
    found = build_report(case.config, case.results, FOLDER, case.runner)  # type: ignore[arg-type]
    (late,) = stack.ledger.late()
    said = [text for kind, text in found.every_message if kind == WARNINGS]
    assert any("(after the record closed) cost" in text for text in said)
    assert found.spent == pytest.approx(before.spent + late.usd)
    (entry,) = report_json(found)["over_hold"]  # type: ignore[misc]
    assert entry["after_record_closed"] is True and entry["seq"] == 0


def test_a_late_overshoot_whose_line_came_in_time_is_named_once() -> None:
    ledger = Ledger(1.0)
    held = ledger.reserve(0.01, "run-1", "model:openai")
    assert isinstance(held, int)
    ledger.close_run("run-1")
    ledger.settle(held, 0.5)
    named = [Overshoot("run-1", "model:openai", 3, 0.01, 0.5, reservation=held)]
    assert unnamed_late(ledger.late(), named) == []
    assert len(unnamed_late(ledger.late(), [])) == 1


def test_two_late_calls_with_the_same_hold_and_cost_are_each_named_by_their_own_number() -> None:
    ledger = Ledger(10.0)
    first = ledger.reserve(0.01, "run-1", "model:openai")
    second = ledger.reserve(0.01, "run-1", "model:openai")
    assert isinstance(first, int) and isinstance(second, int)
    ledger.close_run("run-1")
    ledger.settle(first, 0.5)
    ledger.settle(second, 0.5)
    named = [Overshoot("run-1", "model:openai", 3, 0.01, 0.5, reservation=first)]
    (left,) = unnamed_late(ledger.late(), named)
    assert left.reservation == second and left.usd == 0.5


def test_a_late_call_with_no_line_is_counted_beside_a_call_with_the_same_hold_and_cost() -> None:
    """Call A's line arrives; call B's run closed first, so it has none. Both are named and
    the total holds both costs."""
    ledger = Ledger(10.0)
    a = ledger.reserve(0.01, "run-1", "model:openai")
    b = ledger.reserve(0.01, "run-1", "model:openai")
    assert isinstance(a, int) and isinstance(b, int)
    ledger.settle(a, 0.5)  # in time: its line names it
    ledger.close_run("run-1")
    ledger.settle(b, 0.5)  # after the close: the same hold and cost, and no line
    case = CASES["budget_reached"]()
    case.results[0].over_hold = [Overshoot("run-1", "model:openai", 1, 0.01, 0.5, reservation=a)]
    plain = build_report(case.config, case.results, FOLDER, FakeRunner(stopped_by="budget"))  # type: ignore[arg-type]
    case.runner = FakeRunner(stopped_by="budget", ledger=ledger)  # type: ignore[arg-type]
    found = build_report(case.config, case.results, FOLDER, case.runner)  # type: ignore[arg-type]
    assert [(o.late, o.reservation) for o in found.over_hold] == [(False, a), (True, b)]
    assert found.spent == pytest.approx(plain.spent + 0.5)
    said = [text for kind, text in found.every_message if kind == WARNINGS]
    assert any(text.startswith("2 model calls cost more than their holds") for text in said)


def test_the_line_of_an_overshooting_call_carries_the_ledgers_number_for_it(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(CHAT)
    late_call(stack)  # no line is kept for it by the ledger, but the sender saw one
    (line,) = model_lines(stack)
    (late,) = stack.ledger.late()
    assert line["reservation"] == late.reservation


def test_a_settle_within_its_hold_after_the_run_closed_is_not_an_overshoot() -> None:
    ledger = Ledger(1.0)
    held = ledger.reserve(0.01, "run-1", "model:openai")
    assert isinstance(held, int)
    ledger.close_run("run-1")
    ledger.settle(held, 0.004)
    assert ledger.late() == []


HUGE_INT = b'{"model": "gpt-4.1", "max_tokens": ' + b"9" * 400 + b"}"


def test_a_limit_past_what_the_api_reads_is_left_alone() -> None:
    assert provider_openai.limit_output(HUGE_INT, "/v1/chat/completions", 50) is None
    assert provider_anthropic.limit_output(HUGE_INT, "/v1/messages", 50) is None
    past = b'{"model": "m", "max_tokens": 1000000001}'
    assert provider_openai.limit_output(past, "/v1/chat/completions", 50) is None
    ok = b'{"model": "m", "max_tokens": 1000000000}'
    assert provider_openai.limit_output(ok, "/v1/chat/completions", 50) is not None


def test_a_body_that_names_a_key_twice_is_sent_as_it_is() -> None:
    twice = b'{"model": "m", "metadata": {"a": 1, "a": 2}, "max_tokens": 9000}'
    assert provider_openai.limit_output(twice, "/v1/chat/completions", 50) is None
    assert provider_anthropic.limit_output(twice, "/v1/messages", 50) is None
    assert provider_openai.limit_output(
        twice.replace(b'"a": 2', b'"b": 2'), "/v1/chat/completions", 50
    )


# [agent] hold_output_tokens holds a call for fewer output tokens and leaves its request alone.
CAP = 0.50
CEILING = 16384
SONNET = {**HUGE, "model": "claude-sonnet-4-6"}  # what Deep Agents sends
LONG_REPLY = 20000  # more than CEILING, so the call costs more than its hold


def reply_of(output: int) -> dict[str, Any]:
    return {"content": [], "usage": {"input_tokens": 10, "output_tokens": output}}


def sonnet_shape(output: int = 5) -> Shape:
    return Shape(ANTHROPIC.url, SONNET, reply_of(output), ANTHROPIC.label)


def refusal_of(stack: Stack) -> str:
    with httpx2.Client(transport=stack.transport) as http, pytest.raises(ScrimmageRefused) as no:
        http.post(ANTHROPIC.url, json=SONNET)
    assert stack.sent == []
    return str(no.value)


def test_without_the_setting_a_small_cap_refuses_the_call_as_before(
    stack_for: Callable[..., Stack],
) -> None:
    said = refusal_of(stack_for(sonnet_shape(), limit=CAP))
    assert "one call's hold, $1.9" in said and "above the whole budget, $0.5" in said
    assert "the request's max_tokens (128000) sets its output hold" in said


def test_the_refusal_names_both_settings(stack_for: Callable[..., Stack]) -> None:
    said = refusal_of(stack_for(sonnet_shape(), limit=CAP))
    assert "[agent] max_reply_tokens" in said and "[agent] hold_output_tokens" in said


def test_with_the_setting_a_small_cap_starts_the_call_and_the_request_is_unchanged(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(sonnet_shape(), limit=CAP, hold_output_tokens=CEILING)
    with httpx2.Client(transport=stack.transport) as http:
        assert http.post(ANTHROPIC.url, json=SONNET).status_code == 200
    assert body_of(stack.sent[0]) == SONNET  # the provider sees max_tokens 128000
    hold = (10 * 3.00 + CEILING * 15.00) / 1e6  # claude-sonnet-4-6, input at the estimate
    assert stack.holds[0] == pytest.approx(hold, rel=0.1) and 0.24 < stack.holds[0] < CAP


def test_a_reply_longer_than_the_hold_is_named_and_the_next_call_is_refused(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(sonnet_shape(LONG_REPLY), limit=CAP, hold_output_tokens=CEILING)
    with httpx2.Client(transport=stack.transport) as http:
        http.post(ANTHROPIC.url, json=SONNET)
        with pytest.raises(ScrimmageRefused):
            http.post(ANTHROPIC.url, json=SONNET)
    (over,) = over_holds(model_lines(stack)[:1])
    assert over.usd > over.held and over.usd == pytest.approx(LONG_REPLY * 15.00 / 1e6, rel=0.01)


def test_a_limit_below_the_setting_is_held_as_asked(stack_for: Callable[..., Stack]) -> None:
    body = {**SONNET, "max_tokens": 8000}
    stack = stack_for(
        Shape(ANTHROPIC.url, body, reply_of(5), ANTHROPIC.label),
        limit=CAP,
        hold_output_tokens=CEILING,
    )
    with httpx2.Client(transport=stack.transport) as http:
        http.post(ANTHROPIC.url, json=body)
    assert stack.holds[0] == pytest.approx(8000 * 15.00 / 1e6, rel=0.05)


def test_a_call_that_states_no_limit_is_held_at_the_setting_when_that_is_lower(
    stack_for: Callable[..., Stack],
) -> None:
    body = {"model": "gpt-4.1", "messages": [{"role": "user", "content": "hi"}]}
    url = "https://api.openai.com/v1/chat/completions"
    answer = {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    stack = stack_for(Shape(url, body, answer, "model:openai"), limit=CAP, hold_output_tokens=10)
    with httpx2.Client(transport=stack.transport) as http:
        http.post(url, json=body)
    assert stack.holds[0] < (10 * 2.00 + 64 * 8.00) / 1e6  # the reserve of 64 is cut to 10


# Calls held for fewer tokens than they ask for run one at a time.


def test_the_ledger_grants_one_under_held_call_at_a_time() -> None:
    from scrimmage.budget import Shortfall

    ledger = Ledger(10.0)
    first = ledger.reserve(0.25, "run-1", "a", None, True)
    assert isinstance(first, int)
    second = ledger.reserve(0.25, "run-1", "b", None, True)
    assert isinstance(second, Shortfall) and second.why == "held" and second.serial
    assert second.ticket is not None
    plain = ledger.reserve(0.25, "run-1", "c", None, False)  # a call that is not under-held
    assert isinstance(plain, int)
    ledger.settle(first, 0.1)
    third = ledger.reserve(0.25, "run-1", "b", second.ticket, True)
    assert isinstance(third, int)  # its turn, with its ticket
    again = ledger.reserve(0.25, "run-1", "d", None, True)
    assert isinstance(again, Shortfall) and again.serial


def test_an_under_held_call_never_settles_when_its_run_ended_so_the_next_is_refused() -> None:
    from scrimmage.budget import Shortfall

    ledger = Ledger(10.0)
    assert isinstance(ledger.reserve(0.25, "run-1", "a", None, True), int)
    ledger.close_run("run-1")
    short = ledger.reserve(0.25, "run-2", "b", None, True)
    assert isinstance(short, Shortfall) and short.why == "left"


class Flight:
    """A fake provider that counts the calls it is serving at once."""

    def __init__(self, reply: dict[str, Any], seconds: float) -> None:
        self.reply, self.seconds = reply, seconds
        self.now = self.peak = 0
        self.starts: list[float] = []
        self.ends: list[float] = []

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        loop = asyncio.get_running_loop()
        self.starts.append(loop.time())
        self.now += 1
        self.peak = max(self.peak, self.now)
        await asyncio.sleep(self.seconds)
        self.now -= 1
        self.ends.append(loop.time())
        return httpx2.Response(200, json=self.reply)


def fly(stack: Stack, flight: Flight, body: dict[str, Any], count: int) -> list[object]:
    async def main() -> list[object]:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(flight.handler)) as http:
            return await asyncio.gather(
                *(http.post(ANTHROPIC.url, json=body) for _ in range(count)),
                return_exceptions=True,
            )

    return asyncio.run(main())


def test_ten_calls_at_once_spend_at_most_the_cap_and_one_calls_overshoot(
    stack_for: Callable[..., Stack],
) -> None:
    cap = 2.0
    stack = stack_for(sonnet_shape(128000), limit=cap, hold_output_tokens=CEILING)
    flight = Flight(reply_of(128000), 0.2)
    done = fly(stack, flight, SONNET, 10)
    assert flight.peak == 1  # one under-held call in flight, the rest waited or were refused
    one_overshoot = (128000 - CEILING) * 15.00 / 1e6  # the most one call passes its hold by
    assert stack.ledger.spent <= cap + one_overshoot
    assert any(isinstance(r, httpx2.Response) for r in done)
    assert all(isinstance(r, httpx2.Response | ScrimmageRefused) for r in done)


def test_a_second_under_held_call_waits_until_the_first_settles(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(sonnet_shape(5), limit=CAP, hold_output_tokens=CEILING)
    flight = Flight(reply_of(5), 0.4)
    done = fly(stack, flight, SONNET, 2)
    assert all(isinstance(r, httpx2.Response) for r in done)
    assert flight.peak == 1
    assert flight.starts[1] >= flight.ends[0] - 0.01


def test_calls_within_the_setting_still_run_at_once(stack_for: Callable[..., Stack]) -> None:
    body = {**SONNET, "max_tokens": 8000}
    stack = stack_for(
        Shape(ANTHROPIC.url, body, reply_of(5), ANTHROPIC.label),
        limit=CAP,
        hold_output_tokens=CEILING,
    )
    flight = Flight(reply_of(5), 0.3)
    done = fly(stack, flight, body, 3)
    assert all(isinstance(r, httpx2.Response) for r in done)
    assert flight.peak == 3
    assert "output_held" not in model_lines(stack)[0]


def test_an_under_held_call_is_marked_on_its_line(stack_for: Callable[..., Stack]) -> None:
    stack = stack_for(sonnet_shape(), limit=CAP, hold_output_tokens=CEILING)
    with httpx2.Client(transport=stack.transport) as http:
        http.post(ANTHROPIC.url, json=SONNET)
    assert model_lines(stack)[0]["output_held"] == CEILING


def test_the_refusal_says_the_hold_came_from_the_setting(
    stack_for: Callable[..., Stack],
) -> None:
    stack = stack_for(sonnet_shape(), limit=0.05, hold_output_tokens=CEILING)  # hold is $0.25
    said = refusal_of(stack)
    assert "[agent] hold_output_tokens (16384)" in said
    assert "sets its output hold" not in said and "$0.05" in said


def test_the_too_little_refusal_says_the_hold_came_from_the_setting() -> None:
    from scrimmage.budget import too_little_text

    said = too_little_text(0.2458, 0.4, 0.5, 4096, 128000, CEILING)
    assert "[agent] hold_output_tokens (16384)" in said and "lower the request's" not in said
    assert "was cut to" not in too_little_text(0.2458, 0.4, 0.5, 4096, 128000)


def test_the_budget_line_of_a_refused_under_held_call_names_the_setting() -> None:
    from scrimmage.runner import budget_line
    from test_budget_wait import config_agent

    numbers: dict[str, object] = {
        "usd": 0.2458,
        "spent": 0.0,
        "held": 0.0,
        "limit": 0.05,
        "max_tokens": 128000,
        "hold_output_tokens": CEILING,
    }
    assert "[agent] hold_output_tokens (16384)" in budget_line(
        "budget", numbers, config_agent(parallel=1)
    )
    waiting = {**numbers, "limit": 5.0, "serial": True}
    assert "run one at a time" in budget_line("budget_held", waiting, config_agent(parallel=2))


def test_the_report_counts_held_calls_and_the_overshoot_warning_names_the_setting() -> None:
    import dataclasses

    case = CASES["budget_reached"]()
    agent = dataclasses.replace(case.config.agent, hold_output_tokens=CEILING)
    case.config = dataclasses.replace(case.config, agent=agent)
    case.results[0].output_held = 3
    case.results[0].over_hold = [Overshoot("run-a", "model:anthropic", 4, 0.25, 1.9)]
    case.runner = FakeRunner(stopped_by="budget")
    found = build_report(case.config, case.results, FOLDER, case.runner)  # type: ignore[arg-type]
    said = [text for kind, text in found.every_message if kind == WARNINGS]
    assert (
        "3 model calls were held for 16384 output tokens by [agent] hold_output_tokens; "
        "a longer reply costs more than its hold and can pass the limit"
    ) in said
    assert any("[agent] hold_output_tokens (16384) holds calls for fewer" in t for t in said)
    assert report_json(found)["output_held_calls"] == 3
    plain = found_with([])
    assert "output_held_calls" not in report_json(plain)


def test_under_held_waiters_are_served_first_come_first_served() -> None:
    from scrimmage.budget import Shortfall

    ledger = Ledger(10.0)
    first = ledger.reserve(0.25, "run-1", "a", None, True)
    assert isinstance(first, int)
    early = ledger.reserve(0.25, "run-1", "b", None, True)
    late = ledger.reserve(0.25, "run-1", "c", None, True)
    assert isinstance(early, Shortfall) and isinstance(late, Shortfall)
    ledger.settle(first, 0.1)
    # Nothing is in flight, but the later ticket does not pass the earlier one.
    still = ledger.reserve(0.25, "run-1", "c", late.ticket, True)
    assert isinstance(still, Shortfall) and still.serial
    assert isinstance(ledger.reserve(0.25, "run-1", "b", early.ticket, True), int)


def test_a_call_behind_its_own_runs_open_under_held_stream_is_refused_at_the_short_bound(
    stack_for: Callable[..., Stack],
) -> None:
    import time

    stack_for(sonnet_shape(5), limit=CAP, hold_output_tokens=CEILING, time_limit_s=8.0)

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = [b'{"content":[],', b'"usage":{"input_tokens":10,"output_tokens":5}}']
        return httpx2.Response(
            200, headers={"content-type": "application/json"}, content=iter(body)
        )

    began = time.monotonic()
    with httpx2.Client(transport=httpx2.MockTransport(handler)) as http:
        opened = http.send(http.build_request("POST", ANTHROPIC.url, json=SONNET), stream=True)
        with pytest.raises(ScrimmageRefused) as no:
            http.post(ANTHROPIC.url, json=SONNET)
        opened.close()
    said = str(no.value)
    assert time.monotonic() - began < 6  # half of the run's 8 s, not the whole of it
    assert (
        "this run's own call held under [agent] hold_output_tokens is still open"
        in said.replace("This run's", "this run's")
    )
    assert "lower [agent] parallel" not in said
    assert "make them one after another in this run" in said
