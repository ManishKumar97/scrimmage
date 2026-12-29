"""The budget for a whole test: money is held before each call, then the real cost replaces it."""

import json
import subprocess
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx2
import pytest

from conftest import ACME, EXAMPLE_FAULT, Project, TimeLimit
from fakes.openai_server import FIXTURES, FakeOpenAI
from scrimmage import config
from scrimmage import provider_openai as openai_api
from scrimmage.budget import Ledger, Shortfall
from scrimmage.client import ControlClient, ControlError
from scrimmage.control import ControlServer
from scrimmage.records import RecordStore
from scrimmage.runner import Runner
from test_http_gate import URL, Budget, client, gated, install, make_plan

__all__ = ["gated"]  # the fixture, used by name

Fake = Callable[..., FakeOpenAI]
TOKEN = "e" * 64
RESPONSES = "https://api.openai.com/v1/responses"


def use_agent(project: Project, function: str, settings: str = "runs = 1") -> None:
    """Run another agent of the example, with no fault."""
    project.edit('function = "acme.agent:answer"', f'function = "{function}"\n{settings}')
    project.edit(EXAMPLE_FAULT, "")


def model_line(lines: list[dict[str, object]]) -> dict[str, object]:
    return next(line for line in lines if line.get("kind") == "model")


# The ledger, which keeps the count for the whole test.


def test_four_calls_at_once_cannot_all_take_the_last_cent() -> None:
    ledger = Ledger(0.80)
    first = ledger.reserve(0.79)
    assert isinstance(first, int)
    ledger.settle(first, 0.79)
    start = threading.Barrier(4)

    def call() -> int | Shortfall:
        start.wait()
        return ledger.reserve(0.01)

    with ThreadPoolExecutor(4) as pool:
        calls = [pool.submit(call) for _ in range(4)]
    granted = [call for call in calls if isinstance(call.result(), int)]
    assert len(granted) == 1


def test_the_real_cost_replaces_the_reservation() -> None:
    ledger = Ledger(1.00)
    held = ledger.reserve(0.60)
    waiting = ledger.reserve(0.60)
    assert isinstance(held, int)
    assert isinstance(waiting, Shortfall)
    ledger.settle(held, 0.10)
    assert ledger.spent == pytest.approx(0.10)
    assert ledger.reserved == 0.0
    assert isinstance(ledger.reserve(0.60, ticket=waiting.ticket), int)


def test_no_limit_means_every_reservation_passes() -> None:
    assert isinstance(Ledger(None).reserve(1_000_000.0), int)


# The agent's process asks the runner for money over HTTP.


@pytest.fixture
def control(tmp_path: Path) -> Iterator[ControlServer]:
    server = ControlServer(TOKEN, RecordStore(tmp_path / "r"), ledger=Ledger(0.80))
    server.start()
    server.open_run("run-1", "baseline", {"v": 1})
    yield server
    server.stop()


def test_an_agent_reserves_and_settles_through_the_runner(control: ControlServer) -> None:
    runner = ControlClient(control.url, TOKEN)
    held = runner.reserve("run-1", 0.79)
    settle = {"run": "run-1", "reservation": held, "usd": 0.79}
    assert runner.request("POST", "/v1/budget/settle", settle)[0] == 200
    assert control.ledger.spent == pytest.approx(0.79)
    assert isinstance(runner.reserve("run-1", 0.01), int)
    assert isinstance(runner.reserve("run-1", 0.01), Shortfall)


def test_a_closed_run_can_settle_its_last_call_but_not_reserve_another(
    control: ControlServer,
) -> None:
    runner = ControlClient(control.url, TOKEN)
    held = runner.reserve("run-1", 0.5)
    control.close_run("run-1")
    settle = {"run": "run-1", "reservation": held, "usd": 0.25}
    assert runner.request("POST", "/v1/budget/settle", settle)[0] == 200
    assert control.ledger.spent == pytest.approx(0.25)
    assert control.ledger.reserved == 0.0
    with pytest.raises(ControlError, match="could not be checked"):
        runner.reserve("run-1", 0.01)


@pytest.mark.parametrize(
    ("action", "payload"),
    [
        ("reserve", {}),
        ("reserve", {"usd": "x"}),
        ("reserve", {"usd": -1}),
        ("settle", {"reservation": 1}),
        ("settle", {"reservation": 1, "usd": -1}),
        ("settle", {"reservation": "x", "usd": 0.01}),
    ],
)
def test_a_bad_budget_request_is_refused(
    control: ControlServer, action: str, payload: dict[str, object]
) -> None:
    runner = ControlClient(control.url, TOKEN)
    status, _ = runner.request("POST", f"/v1/budget/{action}", {"run": "run-1", **payload})
    assert status == 400


# What a call costs, and how much is held for it.


@pytest.mark.parametrize(
    ("fixture", "tokens_in", "tokens_out", "dollars"),
    [
        ("chat_tool_call.json", 82, 17, 1.16),
        ("response_text.json", 36, 87, 2.10),
        ("chat_stream_usage.sse", 9, 1, 0.11),
        ("response_stream.sse", 37, 11, 0.59),
    ],
)
def test_a_reply_costs_what_was_worked_out_by_hand(
    fixture: str, tokens_in: int, tokens_out: int, dollars: float
) -> None:
    prices = openai_api.Rates(10_000, 20_000)  # 1 cent an input token, 2 cents an output token
    used = openai_api.usage((FIXTURES / fixture).read_bytes())
    assert (used.input, used.output, used.known) == (tokens_in, tokens_out, True)
    assert openai_api.cost(used.input, used.output, prices) == pytest.approx(dollars)


def test_pings_events_and_line_separators_do_not_hide_a_streams_counts() -> None:
    line_separator = "\u2028"
    body = (
        ": ping\n\nevent: response.completed\n"
        f'data: {{"note": "a{line_separator}b", '
        '"response": {"usage": {"input_tokens": 3, "output_tokens": 4}}}\n\n'
    )
    used = openai_api.usage(body.encode())
    assert (used.input, used.output, used.known) == (3, 4, True)


@pytest.mark.parametrize(
    "body", [b"<html>bad gateway</html>", b"[" * 100_000], ids=["not JSON", "nested too deep"]
)
def test_a_reply_that_cannot_be_read_has_no_counts(body: bytes) -> None:
    assert not openai_api.usage(body).known


def test_a_request_that_is_not_a_json_object_has_no_fields() -> None:
    assert openai_api.request_fields(b"not json") is None
    assert openai_api.request_fields(b"[1]") is None


def test_the_teams_own_price_comes_before_the_shipped_one() -> None:
    shipped = openai_api.price("gpt-4o-mini", {})
    assert shipped is not None
    assert (shipped.input, shipped.cached_input, shipped.output) == (0.15, 0.075, 0.60)
    assert openai_api.price("gpt-4o-mini-2024-07-18", {}) == shipped  # a dated snapshot

    team = openai_api.Rates(9.0, 9.0)
    assert openai_api.price("gpt-4o-mini", {"gpt-4o-mini": team}) == team
    assert openai_api.price("acme-llama-70b", {"acme-llama-70b": team}) == team


@pytest.mark.parametrize("model", ["gpt-4o-audio-preview", "gpt-4o-mini-tts", "gpt-4o-2024"])
def test_a_variant_is_not_priced_like_its_family(model: str) -> None:
    assert openai_api.price(model, {}) is None


@pytest.mark.parametrize(
    ("url", "fields", "output_tokens"),
    [
        (URL, {"max_completion_tokens": 60, "max_tokens": 50}, 60),
        (URL, {"max_tokens": True}, 4096),  # not a number, so the default is held
        (URL, {"max_tokens": 100, "n": 8}, 800),  # every choice is billed
        (URL, {"n": 2}, 2 * 4096),
        (URL, {"max_tokens": 100, "n": 128}, 12_800),  # the most choices the API takes
        # The API refuses these values of n, so they are never billed.
        (URL, {"max_tokens": 100, "n": 129}, 100),
        (URL, {"max_tokens": 100, "n": 0}, 100),
        (URL, {"max_tokens": 100, "n": 8.0}, 100),
        (URL, {"max_tokens": 100, "n": True}, 100),
        # The Responses API has no n.
        (RESPONSES, {"max_output_tokens": 100, "n": 8}, 100),
    ],
)
def test_a_hold_covers_the_longest_reply_of_every_choice(
    gated: None, url: str, fields: dict[str, object], output_tokens: int
) -> None:
    budget = Budget(limit=1000.0)
    install(make_plan(budget=1000.0), budget)
    body = json.dumps({"model": "gpt-4.1", "input": "hi", **fields}).encode()
    client().post(url, content=body)
    input_tokens = len(body) // 4  # the estimate made before the call
    # gpt-4.1 costs $2 in and $8 out per million tokens.
    assert budget.ledger.reserved == pytest.approx((input_tokens * 2 + output_tokens * 8) / 1e6)


def test_calls_at_once_that_pass_their_holds_pass_the_limit_by_that_much(gated: None) -> None:
    budget = Budget(limit=0.10)
    sink, _ = install(make_plan(budget=0.10), budget)
    all_reserved = threading.Barrier(3)
    usage = {"prompt_tokens": 10, "completion_tokens": 8192}  # twice the 4096 held

    def answer(request: httpx2.Request) -> httpx2.Response:
        all_reserved.wait(timeout=10)
        return httpx2.Response(200, json={"choices": [], "usage": usage})

    body = {"model": "gpt-4.1", "messages": [{"role": "user", "content": "hi"}]}
    http = client(answer)
    with ThreadPoolExecutor(3) as pool:
        calls = [pool.submit(http.post, URL, json=body) for _ in range(3)]
    assert [call.result().status_code for call in calls] == [200, 200, 200]

    held = budget.ledger.reserved
    assert held <= 0.10  # so only the cost above the holds can pass the limit
    assert held == pytest.approx(3 * 0.0328, abs=0.0001)
    for reservation, usd in sink.settles:
        budget.ledger.settle(reservation, usd)
    # Each call costs 10 tokens at $2 and 8192 at $8 per million.
    assert budget.ledger.spent == pytest.approx(3 * 0.065556)


# Whole tests, run with scrimmage test.


@pytest.mark.slow
def test_real_costs_and_passed_holds_reach_the_record_and_the_report(
    project: Project, fake_openai: Fake
) -> None:
    use_agent(
        project, "acme.rag:answer", "runs = 1\nmax_cost_usd = 1000\nreserve_output_tokens = 1"
    )
    project.edit(
        "[[test]]\n",
        "[agent.prices]\ngpt-4o-mini = {input = 1, output = 20000}\n"
        "text-embedding-3-small = {input = 10000, output = 0}\n\n[[test]]\n",
    )
    result = project.test(fake_openai(ACME, embedding="embedding"))
    assert result.code == 0, result.out
    # The embedding is 8 tokens in. The chat calls are 82 in and 17 out, twice, then 19 and 10.
    dollars = 8 * 0.01 + (82 + 82 + 19) * 0.000001 + (17 + 17 + 10) * 0.02
    assert result.summaries()[0]["cost_usd"] == pytest.approx(dollars)
    assert "model calls cost $0.9602 of a budget of $1000" in result.out
    assert "warning: 3 model calls cost more than their holds, $0.8193 above" in result.out
    assert " call 3: model:openai, cost $0.3401 against a hold of $0.0202" in result.out


@pytest.mark.parametrize("runs", ["runs = 1", "runs = 8\nparallel = 4"], ids=["one", "parallel"])
@pytest.mark.slow
def test_a_budget_that_cannot_cover_a_call_stops_the_test(
    project: Project, fake_openai: Fake, runs: str
) -> None:
    use_agent(project, "acme.rag:answer", f"{runs}\nmax_cost_usd = 0.00001")
    fake = fake_openai([], embedding="embedding")
    result = project.test(fake)
    assert result.code == 2, result.out
    assert set(fake.paths) == {"/v1/embeddings"}  # the chat call was never sent
    outcomes = {summary["outcome"] for summary in result.summaries()}
    assert "not reserved" in outcomes
    assert outcomes <= {"not reserved", "stopped"}
    assert "a model call could not be reserved: one call's hold, $" in result.out
    assert ", is above the whole budget, $1e-05, so it can never fit" in result.out
    assert "calls in flight" not in result.out
    assert "was reached" not in result.out


@pytest.mark.slow
def test_a_model_with_no_price_is_refused_and_never_treated_as_free(
    project: Project, fake_openai: Fake
) -> None:
    use_agent(project, "acme.rag:answer_priceless")
    fake = fake_openai([])
    result = project.test(fake)
    assert result.code == 2, result.out
    assert fake.paths == []  # the call was never sent
    assert [summary["outcome"] for summary in result.summaries()] == ["refused call"]
    assert "[agent.prices]" in result.out
    assert "acme-llama-70b" in result.out


@pytest.mark.slow
def test_with_the_budget_off_a_model_needs_no_price_and_its_tokens_are_counted(
    project: Project, fake_openai: Fake
) -> None:
    use_agent(project, "acme.rag:answer_priceless", 'runs = 1\nmax_cost_usd = "none"')
    result = project.test(fake_openai(["chat_answer"]))
    assert result.finished, result.out
    (lines,) = result.records()
    assert model_line(lines)["tokens"] == {"input": 19, "output": 10, "cached": 0}
    assert "of no budget" in result.out


@pytest.mark.slow
def test_a_streams_token_counts_are_recorded(project: Project, fake_openai: Fake) -> None:
    use_agent(project, "acme.rag:answer_streamed")
    result = project.test(fake_openai(["chat_stream_usage"]))
    (lines,) = result.records()
    assert model_line(lines)["cost_estimated"] is False
    assert model_line(lines)["tokens"] == {"input": 9, "output": 1, "cached": 0}


@pytest.mark.slow
def test_the_cost_of_a_stream_without_token_counts_is_marked_as_estimated(
    project: Project, fake_openai: Fake
) -> None:
    use_agent(project, "acme.rag:answer_streamed")
    result = project.test(fake_openai(["chat_stream"]))
    (lines,) = result.records()
    assert model_line(lines)["cost_estimated"] is True
    assert model_line(lines)["stream"] is True
    assert result.summaries()[0]["answer"] == "Hello"


@pytest.mark.slow
def test_a_reply_that_costs_more_than_reserved_is_visible(
    project: Project, fake_openai: Fake
) -> None:
    use_agent(project, "acme.rag:answer_short", "runs = 1\nmax_cost_usd = 0.00001")
    result = project.test(fake_openai(["acme_get_order"]))  # 17 output tokens, with 1 held
    assert "spent more than its budget" in result.out


@pytest.mark.slow
def test_a_call_after_the_budget_is_spent_ends_the_run_as_budget_reached(
    project: Project, fake_openai: Fake
) -> None:
    use_agent(project, "acme.rag:answer_short_twice", "runs = 1\nmax_cost_usd = 0.00001")
    result = project.test(fake_openai(["acme_get_order"]))  # the first call overspends
    assert [summary["outcome"] for summary in result.summaries()] == ["budget reached"], result.out
    assert "test mistake: the budget of $1e-05 was reached: $0.0000 was spent" in result.out


# A test that made no model call may have a budget that is not working.


@pytest.mark.slow
def test_only_a_test_with_no_model_call_in_its_baseline_fails_for_it(
    project: Project, fake_openai: Fake
) -> None:
    use_agent(project, "acme.rag:answer_if_asked")
    with project.toml.open("a") as toml:
        toml.write('\n[[test]]\nname = "offline"\nquestion = "no model please"\nexpect = ["off"]\n')
    result = project.test(fake_openai(["chat_answer"]))
    assert result.code == 2
    assert "offline: no baseline run made a model call" in result.out
    assert "order-status: no baseline" not in result.out
    assert "1 run answered with no model call" in result.out


@pytest.mark.slow
def test_a_run_refused_before_its_first_model_call_says_nothing_about_the_budget(
    project: Project,
) -> None:
    use_agent(project, "acme.slow:refuse_then_hang")
    result = project.test()
    assert result.code == 2
    assert "the budget is not working" not in result.out


# How the other runs end when one run stops the test.


@pytest.mark.parametrize(
    ("function", "message"),
    [
        ("answer_one_stops_the_rest", "[agent.prices]"),
        ("answer_one_odd_tool_stops_the_rest", "a tool of type teleport"),
        ("answer_one_unseen_stops_the_rest", "lookup_order"),
    ],
    ids=["no price", "unknown tool type", "unseen tool"],
)
@pytest.mark.slow
def test_runs_stopped_because_another_run_stopped_the_test_are_not_errors(
    project: Project, fake_openai: Fake, function: str, message: str
) -> None:
    use_agent(project, f"acme.rag:{function}", "runs = 3\nparallel = 3")
    result = project.test(fake_openai([]))
    outcomes = sorted(str(summary["outcome"]) for summary in result.summaries())
    assert outcomes == ["refused call", "stopped", "stopped"], result.out
    assert result.code == 2, result.out
    assert message in result.out


@pytest.mark.slow
def test_a_run_that_finishes_by_itself_during_a_stop_keeps_its_answer(
    project: Project, fake_openai: Fake
) -> None:
    use_agent(project, "acme.rag:answer_one_stops_one_finishes", "runs = 2\nparallel = 2")
    result = project.test(fake_openai([]))
    outcomes = sorted(str(summary["outcome"]) for summary in result.summaries())
    assert outcomes == ["answered", "refused call"]


@pytest.mark.slow
def test_a_program_started_during_a_stop_is_stopped_too(
    project: Project, monkeypatch: pytest.MonkeyPatch, time_limit: TimeLimit
) -> None:
    use_agent(project, "acme.slow:hang")
    runner = Runner(config.load(project.toml))
    real_popen = subprocess.Popen

    def popen_then_cancel(*args: Any, **kwargs: Any) -> Any:
        process = real_popen(*args, **kwargs)
        runner.cancelled = True  # the stop lands just after the program started
        return process

    monkeypatch.setattr("scrimmage.runner.subprocess.Popen", popen_then_cancel)
    results = runner.run_all()
    assert time_limit.reached == [False]  # stopped, not left to reach its time limit
    assert [result.outcome for result in results] == ["stopped"]
