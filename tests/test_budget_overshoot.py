"""A model call that costs more than the amount held for it is counted in full and reported."""

import asyncio
import io
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, NamedTuple

import httpx2
import pytest

from report_cases import CASES, FakeLedger, FakeRunner
from scrimmage import http_gate, provider_anthropic, provider_openai, state
from scrimmage.budget import Ledger, Overshoot, Shortfall
from scrimmage.client import ControlClient, ControlError, Sender
from scrimmage.control import ControlServer
from scrimmage.errors import ScrimmageRefused
from scrimmage.outcomes import WARNINGS
from scrimmage.records import RecordStore
from scrimmage.runner import (
    Report,
    budget_line,
    build_report,
    over_holds,
    print_report,
    report_json,
)
from test_http_gate import make_plan

TOKEN = "e" * 64
MESSAGES = [{"role": "user", "content": "hi"}]
CHAT_PATH = "/v1/chat/completions"
CHAT_URL = f"https://api.openai.com{CHAT_PATH}"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
GPT_OUTPUT_PRICE = 8.00 / 1e6  # dollars for one gpt-4.1 output token
SONNET_OUTPUT_PRICE = 15.00 / 1e6
MAX_REPLY = 100  # [agent] max_reply_tokens, which limits the request itself
HOLD_OUTPUT = 16384  # [agent] hold_output_tokens, which only holds less money


def openai_reply(output_tokens: int) -> dict[str, Any]:
    return {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": output_tokens}}


def anthropic_reply(output_tokens: int) -> dict[str, Any]:
    return {"content": [], "usage": {"input_tokens": 10, "output_tokens": output_tokens}}


class ModelCall(NamedTuple):
    url: str
    body: dict[str, Any]
    reply: dict[str, Any]
    label: str
    cost: float


# Each reply is billed for 8000 output tokens, far more than the call holds.
CHAT = ModelCall(
    CHAT_URL,
    {"model": "gpt-4.1", "messages": MESSAGES},
    openai_reply(8000),
    "model:openai",
    0.06402,
)
RESPONSES = ModelCall(
    "https://api.openai.com/v1/responses",
    {"model": "gpt-4.1", "input": "hi"},
    {"output": [], "usage": {"input_tokens": 10, "output_tokens": 8000}},
    "model:openai",
    0.06402,
)
ANTHROPIC = ModelCall(
    ANTHROPIC_URL,
    {"model": "claude-sonnet-4-5", "max_tokens": 16, "messages": MESSAGES},
    anthropic_reply(8000),
    "model:anthropic",
    0.12003,
)
HUGE_LIMIT = {"model": "claude-sonnet-4-6", "max_tokens": 128000, "messages": MESSAGES}


class GatedRun:
    """One run with a real ledger and control server. Only the model provider is fake."""

    def __init__(self, folder: Path, reply: dict[str, Any], budget: float, **settings: Any) -> None:
        self.reply = reply
        self.sent: list[httpx2.Request] = []
        self.held: list[float] = []  # the money on hold as each request was sent
        self.lines: list[dict[str, Any]] = []
        self.ledger = Ledger(budget)
        self.control = ControlServer(TOKEN, RecordStore(folder), ledger=self.ledger)
        self.control.start()
        self.control.open_run("run-1", "baseline", {"v": 1})
        self.client = ControlClient(self.control.url, TOKEN)
        # The sender is never started, so each call's cost reaches the ledger with the next call.
        sender = Sender(self.client, "run-1")
        put = sender.put

        def keep_line(line: dict[str, object], *, keep: bool = False) -> bool:
            self.lines.append(line)
            return put(line, keep=keep)

        sender.put = keep_line  # type: ignore[method-assign]
        plan = make_plan(budget=budget, reserve_output_tokens=64, **settings)
        run = state.RunState(plan, sender, [])
        state.install(run)
        http_gate.patch(httpx2, http_gate.Context(run, self.client, sender, list[str]().append))
        self.http = httpx2.Client(transport=httpx2.MockTransport(self.answer))

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        self.sent.append(request)
        self.held.append(self.ledger.reserved)
        return httpx2.Response(200, json=self.reply)

    def model_lines(self) -> list[dict[str, Any]]:
        return [line for line in self.lines if line.get("kind") == "model"]

    def stop(self) -> None:
        self.http.close()
        self.control.stop()
        state.install(None)


@pytest.fixture
def start_run(tmp_path: Path) -> Iterator[Callable[..., GatedRun]]:
    runs: list[GatedRun] = []

    def start(reply: dict[str, Any], budget: float = 0.06, **settings: Any) -> GatedRun:
        runs.append(GatedRun(tmp_path / "records", reply, budget, **settings))
        return runs[-1]

    yield start
    for run in runs:
        run.stop()


def make_report(
    over_hold: list[Overshoot] | None = None,
    ledger: Ledger | None = None,
    output_limited: int = 0,
    output_held: int = 0,
    **settings: Any,
) -> Report:
    """The report of a test whose first run had these overshoots and counts."""
    case = CASES["budget_reached"]()
    config = replace(case.config, agent=replace(case.config.agent, **settings))
    case.results[0].over_hold = over_hold or []
    case.results[0].output_limited = output_limited
    case.results[0].output_held = output_held
    runner = FakeRunner(stopped_by="budget", ledger=ledger or FakeLedger())  # type: ignore[arg-type]
    return build_report(config, case.results, Path("/records"), runner)  # type: ignore[arg-type]


def warnings_in(report: Report) -> list[str]:
    return [text for kind, text in report.every_message if kind == WARNINGS]


# A call that costs more than its hold.


@pytest.mark.parametrize("call", [CHAT, RESPONSES, ANTHROPIC], ids=["chat", "responses", "claude"])
def test_a_call_that_costs_more_than_its_hold_is_counted_in_full(
    start_run: Callable[..., GatedRun], call: ModelCall
) -> None:
    run = start_run(call.reply)
    assert run.http.post(call.url, json=call.body).status_code == 200
    with pytest.raises(ScrimmageRefused, match="the test's budget cannot cover this call") as error:
        run.http.post(call.url, json=call.body)
    assert "what is left of the budget is less than one call's hold" in str(error.value)
    assert "[agent] max_reply_tokens" in str(error.value)

    assert run.ledger.spent == pytest.approx(call.cost)
    first, second = run.model_lines()
    assert (second["action"], second["reason"]) == ("refused", "budget")
    (over,) = over_holds([first])
    assert (over.run, over.label, over.seq) == ("run-1", call.label, 1)
    assert over.usd == pytest.approx(call.cost)
    assert over.held == pytest.approx(run.held[0], abs=1e-8)

    # Without a setting that limits replies, the request is sent as the agent wrote it.
    assert json.loads(run.sent[0].content) == call.body
    assert "output_limited" not in first


def test_an_async_call_is_limited_and_its_overshoot_is_counted(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(CHAT.reply, max_reply_tokens=MAX_REPLY)

    async def call_twice() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(run.answer)) as http:
            assert (await http.post(CHAT.url, json=CHAT.body)).status_code == 200
            with pytest.raises(ScrimmageRefused):
                await http.post(CHAT.url, json=CHAT.body)

    asyncio.run(call_twice())
    assert json.loads(run.sent[0].content)["max_completion_tokens"] == MAX_REPLY
    assert run.ledger.spent == pytest.approx(CHAT.cost)
    (over,) = over_holds(run.model_lines())
    assert over.usd == pytest.approx(CHAT.cost)


def test_only_a_call_with_a_known_cost_above_its_hold_is_an_overshoot() -> None:
    line: dict[str, object] = {"run": "run-1", "call": "model:openai", "seq": 2, "cost_usd": 0.5}
    lines = [{**line, "held_usd": 0.01}, line, {**line, "held_usd": 0.01, "cost_usd": None}]
    assert over_holds(lines) == [Overshoot("run-1", "model:openai", 2, 0.01, 0.5)]


# What the report says.


def test_one_overshoot_is_named_in_the_report_and_its_json() -> None:
    report = make_report([Overshoot("run-a", "model:openai", 7, 0.0328, 0.2301)])
    warning = (
        "run-a: model:openai (call 7) cost $0.2301 but was held at $0.0328, "
        "so $0.1973 was spent that no check had counted; set max_tokens on the call, "
        "or [agent] max_reply_tokens to limit every call"
    )
    output = io.StringIO()
    print_report(report, output)
    assert warning in output.getvalue()
    assert warning in warnings_in(report)
    assert report_json(report)["over_hold"] == [
        {"run": "run-a", "call": "model:openai", "seq": 7, "held_usd": 0.0328, "cost_usd": 0.2301}
    ]


def test_many_overshoots_are_one_warning_and_each_is_in_the_json() -> None:
    over = [Overshoot(f"run-{n}", "model:openai", n + 1, 0.01, 0.02 + n / 100) for n in range(8)]
    report = make_report(over)
    (warning,) = [text for text in warnings_in(report) if "cost more than their holds" in text]
    assert warning.startswith(
        "8 model calls cost more than their holds, $0.3600 above them together; "
        "the largest, run-7 call 8: model:openai, cost $0.0900 against a hold of $0.0100"
    )
    entries: Any = report_json(report)["over_hold"]
    assert [entry["run"] for entry in entries] == [f"run-{n}" for n in range(8)]


def test_a_report_with_no_overshoot_does_not_mention_one() -> None:
    report = make_report()
    assert report_json(report)["over_hold"] == []
    assert "output_held_calls" not in report_json(report)
    assert not any("held" in text for text in warnings_in(report))


def test_the_report_counts_the_calls_whose_reply_was_limited() -> None:
    report = make_report(output_limited=3, max_reply_tokens=MAX_REPLY)
    assert (
        "3 model calls had the output limit set or lowered to 100 tokens by "
        "[agent] max_reply_tokens, so a reply can end there"
    ) in warnings_in(report)


def test_the_report_counts_the_calls_held_for_fewer_tokens() -> None:
    over = [Overshoot("run-a", "model:anthropic", 4, 0.25, 1.9)]
    report = make_report(over, output_held=3, hold_output_tokens=HOLD_OUTPUT)
    warnings = warnings_in(report)
    assert (
        "3 model calls were held for 16384 output tokens by [agent] hold_output_tokens; "
        "a longer reply costs more than its hold and can pass the limit"
    ) in warnings
    assert any("[agent] hold_output_tokens (16384) holds calls for fewer" in w for w in warnings)
    assert report_json(report)["output_held_calls"] == 3


# A cost that arrives after its run closed.


def test_a_cost_that_arrives_after_the_run_closed_is_still_reported(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(CHAT.reply)

    def close_then_answer(request: httpx2.Request) -> httpx2.Response:
        run.control.close_run("run-1")
        return run.answer(request)

    with httpx2.Client(transport=httpx2.MockTransport(close_then_answer)) as http:
        assert http.post(CHAT.url, json=CHAT.body).status_code == 200
    with pytest.raises(ControlError):  # refused, but it carries the first call's cost
        run.client.reserve("run-1", 0.001)

    (late,) = run.ledger.late()
    assert (late.run, late.label, late.late) == ("run-1", "model:openai", True)
    assert late.held == pytest.approx(run.held[0])
    assert late.usd == pytest.approx(CHAT.cost)
    (line,) = run.model_lines()
    assert line["reservation"] == late.reservation

    report = make_report(ledger=run.ledger)
    assert report.spent == pytest.approx(make_report().spent + CHAT.cost)
    assert any("(after the record closed) cost $0.0640" in text for text in warnings_in(report))
    (entry,) = report_json(report)["over_hold"]  # type: ignore[misc]
    assert entry["after_record_closed"] is True


def test_calls_with_the_same_hold_and_cost_are_each_counted_once() -> None:
    ledger = Ledger(10.0)
    in_time, late_with_line, late_without_line = (
        ledger.reserve(0.01, "run-1", "model:openai") for _ in range(3)
    )
    assert isinstance(in_time, int)
    assert isinstance(late_with_line, int)
    assert isinstance(late_without_line, int)
    ledger.settle(in_time, 0.5)
    ledger.close_run("run-1")
    ledger.settle(late_with_line, 0.5)
    ledger.settle(late_without_line, 0.5)

    named = [
        Overshoot("run-1", "model:openai", 1, 0.01, 0.5, reservation=in_time),
        Overshoot("run-1", "model:openai", 2, 0.01, 0.5, reservation=late_with_line),
    ]
    report = make_report(named, ledger)
    numbers = [over.reservation for over in report.over_hold]
    assert numbers == [in_time, late_with_line, late_without_line]
    # The two calls with a line are already in their run's cost.
    assert report.spent == pytest.approx(make_report().spent + 0.5)
    assert any(text.startswith("3 model calls cost more") for text in warnings_in(report))


def test_a_late_cost_within_its_hold_is_not_an_overshoot() -> None:
    ledger = Ledger(1.0)
    reservation = ledger.reserve(0.01, "run-1", "model:openai")
    assert isinstance(reservation, int)
    ledger.close_run("run-1")
    ledger.settle(reservation, 0.004)
    assert ledger.late() == []


# [agent] max_reply_tokens lowers the limit in the request, so a reply cannot pass its hold.


@pytest.mark.parametrize(
    ("call", "key"),
    [(CHAT, "max_completion_tokens"), (RESPONSES, "max_output_tokens")],
    ids=["chat", "responses"],
)
def test_a_call_with_no_limit_is_sent_with_one_and_held_at_it(
    start_run: Callable[..., GatedRun], call: ModelCall, key: str
) -> None:
    run = start_run(call.reply, max_reply_tokens=MAX_REPLY)
    run.http.post(call.url, json=call.body)
    (request,) = run.sent
    assert json.loads(request.content) == {**call.body, key: MAX_REPLY}
    assert int(request.headers["content-length"]) == len(request.content)
    assert run.held[0] == pytest.approx(MAX_REPLY * GPT_OUTPUT_PRICE, rel=0.1)
    assert run.model_lines()[0]["output_limited"] == MAX_REPLY


def test_a_huge_limit_is_lowered_and_the_record_keeps_the_original_request(
    start_run: Callable[..., GatedRun],
) -> None:
    # A thinking budget just below the new limit is allowed.
    body = {**HUGE_LIMIT, "thinking": {"type": "enabled", "budget_tokens": MAX_REPLY - 1}}
    run = start_run(anthropic_reply(5), max_reply_tokens=MAX_REPLY)
    assert run.http.post(ANTHROPIC_URL, json=body).status_code == 200
    assert json.loads(run.sent[0].content) == {**body, "max_tokens": MAX_REPLY}
    (line,) = run.model_lines()
    assert line["output_limited"] == MAX_REPLY
    assert '"max_tokens":128000' in line["args"]["preview"].replace(" ", "")


def test_a_thinking_budget_that_does_not_fit_the_lowered_limit_is_refused(
    start_run: Callable[..., GatedRun],
) -> None:
    body = {**HUGE_LIMIT, "thinking": {"type": "enabled", "budget_tokens": MAX_REPLY}}
    run = start_run(anthropic_reply(5), max_reply_tokens=MAX_REPLY)
    with pytest.raises(ScrimmageRefused, match=r"max_reply_tokens \(100\).*thinking budget"):
        run.http.post(ANTHROPIC_URL, json=body)
    assert run.sent == []
    (line,) = run.model_lines()
    assert (line["action"], line["reason"]) == ("refused", "output_limit")


def test_calls_with_limited_replies_never_pass_the_budget(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(openai_reply(MAX_REPLY), max_reply_tokens=MAX_REPLY)
    with pytest.raises(ScrimmageRefused):
        for _ in range(500):
            run.http.post(CHAT.url, json=CHAT.body)
    assert run.sent
    assert run.ledger.spent <= 0.06
    assert all("held_usd" not in line for line in run.model_lines())


LARGEST_LIMIT = 1_000_000_000  # a larger number is not read as a token count


@pytest.mark.parametrize("key", ["max_tokens", "max_completion_tokens", "max_output_tokens"])
def test_an_openai_limit_is_lowered_in_its_own_key(key: str) -> None:
    body = {"model": "m", "n": 2, key: LARGEST_LIMIT, "temperature": 0.1}
    lowered = provider_openai.limit_output(json.dumps(body).encode(), CHAT_PATH, 50)
    assert lowered is not None
    assert json.loads(lowered) == {**body, key: 50}


def test_an_anthropic_limit_is_lowered() -> None:
    body = b'{"max_tokens": %d}' % LARGEST_LIMIT
    assert provider_anthropic.limit_output(body, "/v1/messages", 50) == b'{"max_tokens":50}'


@pytest.mark.parametrize(
    "body",
    [
        b'{"max_tokens": 50}',
        b'{"max_tokens": 0}',
        b'{"max_tokens": null}',
        b'{"max_tokens": true}',
        b'{"max_tokens": "9000"}',
        b'{"max_tokens": 9000.5}',
        b'{"max_tokens": %d}' % (LARGEST_LIMIT + 1),
        b'{"max_tokens": 9000, "metadata": {"a": 1, "a": 2}}',  # the same key twice
        b'{"max_tokens": 9000, "user": "\\ud800"}',  # text that cannot be written again
        b'{"max_tokens": 9000, "temperature": 1e400}',  # a number too large for a float
        b"not json",
    ],
)
def test_a_request_whose_limit_cannot_be_lowered_is_left_alone(body: bytes) -> None:
    assert provider_openai.limit_output(body, CHAT_PATH, 50) is None
    assert provider_anthropic.limit_output(body, "/v1/messages", 50) is None


def test_no_limit_is_added_where_the_api_does_not_expect_one() -> None:
    body = b'{"model": "m"}'
    assert provider_openai.limit_output(body, "/v1/embeddings", 50) is None
    assert provider_anthropic.limit_output(body, "/v1/messages", 50) is None


@pytest.mark.parametrize(
    "body",
    [
        b'{"model": "gpt-4.1", "messages": [{"content": "\\ud800"}]}',
        b'{"model": "gpt-4.1", "temperature": 1e400}',
    ],
    ids=["broken text", "huge number"],
)
def test_a_request_that_cannot_be_written_again_is_sent_unchanged(
    start_run: Callable[..., GatedRun], body: bytes
) -> None:
    run = start_run(CHAT.reply, max_reply_tokens=MAX_REPLY)
    assert run.http.post(CHAT.url, content=body).status_code == 200
    assert run.sent[0].content == body
    assert "output_limited" not in run.model_lines()[0]


# [agent] hold_output_tokens holds less money and leaves the request alone.


def test_a_huge_limit_is_refused_and_the_refusal_names_both_settings(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(anthropic_reply(5), budget=0.50)
    with pytest.raises(ScrimmageRefused) as error:
        run.http.post(ANTHROPIC_URL, json=HUGE_LIMIT)
    assert run.sent == []
    message = str(error.value)
    assert "one call's hold, $1.92" in message
    assert "above the whole budget, $0.5" in message
    assert "the request's max_tokens (128000) sets its output hold" in message
    assert "[agent] max_reply_tokens" in message
    assert "[agent] hold_output_tokens" in message


def test_a_smaller_hold_starts_the_call_and_a_longer_reply_is_counted_in_full(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(anthropic_reply(20000), budget=0.50, hold_output_tokens=HOLD_OUTPUT)
    assert run.http.post(ANTHROPIC_URL, json=HUGE_LIMIT).status_code == 200
    with pytest.raises(ScrimmageRefused) as error:
        run.http.post(ANTHROPIC_URL, json=HUGE_LIMIT)
    assert "cut to [agent] hold_output_tokens (16384)" in str(error.value)
    assert "lower the request's" not in str(error.value)

    (request,) = run.sent
    assert json.loads(request.content) == HUGE_LIMIT
    assert run.held[0] == pytest.approx(HOLD_OUTPUT * SONNET_OUTPUT_PRICE, rel=0.01)
    first = run.model_lines()[0]
    assert first["output_held"] == HOLD_OUTPUT
    (over,) = over_holds([first])
    assert over.usd == pytest.approx(0.30003)
    assert run.ledger.spent == pytest.approx(0.30003)


def test_a_smaller_hold_that_is_still_too_big_says_which_setting_to_lower(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(anthropic_reply(5), budget=0.05, hold_output_tokens=HOLD_OUTPUT)
    with pytest.raises(ScrimmageRefused) as error:
        run.http.post(ANTHROPIC_URL, json=HUGE_LIMIT)
    assert "[agent] hold_output_tokens (16384)" in str(error.value)
    assert "sets its output hold" not in str(error.value)


def test_a_call_that_states_no_limit_is_held_at_the_smaller_setting(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(openai_reply(5), hold_output_tokens=10)
    run.http.post(CHAT.url, json=CHAT.body)
    assert run.held[0] < 64 * GPT_OUTPUT_PRICE  # reserve_output_tokens is 64


def test_the_report_explains_a_call_that_a_smaller_hold_kept_out() -> None:
    agent = CASES["budget_reached"]().config.agent
    numbers: dict[str, object] = {
        "usd": 0.2458,
        "limit": 0.05,
        "max_tokens": 128000,
        "hold_output_tokens": HOLD_OUTPUT,
    }
    assert "[agent] hold_output_tokens (16384)" in budget_line("budget", numbers, agent)
    waiting = {**numbers, "limit": 5.0, "serial": True}
    assert "run one at a time" in budget_line("budget_held", waiting, agent)


# Calls held for fewer tokens than they ask for run one at a time, so only one can overshoot.


def test_calls_with_a_smaller_hold_are_granted_one_at_a_time_in_order() -> None:
    ledger = Ledger(10.0)
    first = ledger.reserve(0.25, "run-1", "a", under_held=True)
    second = ledger.reserve(0.25, "run-1", "b", under_held=True)
    third = ledger.reserve(0.25, "run-1", "c", under_held=True)
    assert isinstance(first, int)
    assert isinstance(second, Shortfall)
    assert isinstance(third, Shortfall)
    assert (second.why, second.serial) == ("held", True)
    # A call with a full hold does not wait for them.
    assert isinstance(ledger.reserve(0.25, "run-1", "d"), int)

    ledger.settle(first, 0.1)
    third = ledger.reserve(0.25, "run-1", "c", third.ticket, under_held=True)
    assert isinstance(third, Shortfall)
    assert third.serial
    assert isinstance(ledger.reserve(0.25, "run-1", "b", second.ticket, under_held=True), int)


def test_a_smaller_hold_left_by_an_ended_run_refuses_the_next_one() -> None:
    ledger = Ledger(10.0)
    ledger.reserve(0.25, "run-1", "a", under_held=True)
    ledger.close_run("run-1")
    refused = ledger.reserve(0.25, "run-2", "b", under_held=True)
    assert isinstance(refused, Shortfall)
    assert refused.why == "left"


def call_at_once(
    run: GatedRun, body: dict[str, Any], count: int
) -> tuple[list[httpx2.Response | BaseException], int]:
    """Make the calls together. Returns their results and the most that were open at once."""
    open_calls = 0
    most_open = 0

    async def answer(request: httpx2.Request) -> httpx2.Response:
        nonlocal open_calls, most_open
        open_calls += 1
        most_open = max(most_open, open_calls)
        await asyncio.sleep(0.3)
        open_calls -= 1
        return run.answer(request)

    async def make_calls() -> list[httpx2.Response | BaseException]:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as http:
            calls = [http.post(ANTHROPIC_URL, json=body) for _ in range(count)]
            return await asyncio.gather(*calls, return_exceptions=True)

    return asyncio.run(make_calls()), most_open


def test_ten_calls_at_once_pass_the_budget_by_at_most_one_overshoot(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(anthropic_reply(128000), budget=2.20, hold_output_tokens=HOLD_OUTPUT)
    results, most_open = call_at_once(run, HUGE_LIMIT, 10)
    assert most_open == 1
    # Each reply costs $1.92. After one, a second hold of $0.25 still fits. After two, none does.
    assert sum(isinstance(result, httpx2.Response) for result in results) == 2
    assert sum(isinstance(result, ScrimmageRefused) for result in results) == 8
    assert run.ledger.spent == pytest.approx(2 * 1.92003)


def test_a_second_call_with_a_smaller_hold_waits_for_the_first(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(anthropic_reply(5), budget=0.50, hold_output_tokens=HOLD_OUTPUT)
    results, most_open = call_at_once(run, HUGE_LIMIT, 2)
    assert all(isinstance(result, httpx2.Response) for result in results)
    assert most_open == 1


def test_calls_that_ask_for_less_than_the_setting_run_at_once(
    start_run: Callable[..., GatedRun],
) -> None:
    run = start_run(anthropic_reply(5), budget=0.50, hold_output_tokens=HOLD_OUTPUT)
    results, most_open = call_at_once(run, {**HUGE_LIMIT, "max_tokens": 8000}, 3)
    assert all(isinstance(result, httpx2.Response) for result in results)
    assert most_open == 3
    assert run.held[0] == pytest.approx(3 * 8000 * SONNET_OUTPUT_PRICE, rel=0.01)
    assert all("output_held" not in line for line in run.model_lines())


def test_a_call_behind_its_own_runs_open_stream_is_refused_early(
    start_run: Callable[..., GatedRun],
) -> None:
    start_run({}, budget=0.50, hold_output_tokens=HOLD_OUTPUT, time_limit_s=8.0)

    def stream_reply(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=iter([json.dumps(anthropic_reply(5)).encode()]))

    started = time.monotonic()
    with (
        httpx2.Client(transport=httpx2.MockTransport(stream_reply)) as http,
        http.stream("POST", ANTHROPIC_URL, json=HUGE_LIMIT),
        pytest.raises(ScrimmageRefused) as error,
    ):
        http.post(ANTHROPIC_URL, json=HUGE_LIMIT)
    assert time.monotonic() - started < 6  # half of the run's 8 seconds, not all of them
    message = str(error.value)
    assert "This run's own call held under [agent] hold_output_tokens is still open" in message
    assert "make them one after another in this run" in message
    assert "lower [agent] parallel" not in message
