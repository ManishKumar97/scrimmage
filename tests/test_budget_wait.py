"""Tests of what a model call does when calls in flight hold the budget."""

import asyncio
import dataclasses
import random
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import cast

import httpx2
import pytest

from conftest import EXAMPLE_FAULT, Project, TimeLimit
from fakes.openai_server import FakeOpenAI
from scrimmage import config, http_gate
from scrimmage.budget import Held, Ledger, Shortfall
from scrimmage.client import ControlClient, ControlError
from scrimmage.config import Agent
from scrimmage.control import ControlServer
from scrimmage.errors import ScrimmageRefused
from scrimmage.records import RecordStore
from scrimmage.runner import RunResult, budget_line, budget_refusal, stop_numbers
from test_http_gate import BODY, URL, Budget, answer, client, gated, install, make_plan

Fake = Callable[..., FakeOpenAI]
TOKEN = "f" * 64
LABEL = "model:openai"
__all__ = ["gated"]  # the fixture, used by name


def take_hold(ledger: Ledger, usd: float, run: str) -> int:
    return cast(int, ledger.reserve(usd, run, LABEL))


def join_line(ledger: Ledger, usd: float, run: str) -> Shortfall:
    return cast(Shortfall, ledger.reserve(usd, run, LABEL))


def calls_waiting(ledger: Ledger) -> int:
    return len(ledger._line)


class Clock:
    """Replaces the gate's clock, so a long wait takes no real time.

    The event runs once, when the gate has waited event_at seconds.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        event_at: float = float("inf"),
        event: Callable[[], object] = lambda: None,
    ) -> None:
        self.start = self.now = time.monotonic()
        self.event_at = event_at
        self.event = event
        self.pauses: list[float] = []
        monkeypatch.setattr(http_gate, "time", self)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += max(seconds, 1e-6)  # a real clock always moves on
        if self.waited >= self.event_at:
            self.event_at = float("inf")
            self.event()

    @property
    def waited(self) -> float:
        return self.now - self.start


# The line of waiting calls


def test_a_waiting_call_goes_through_once_the_call_in_flight_ends() -> None:
    ledger = Ledger(0.10)
    in_flight = take_hold(ledger, 0.06, "run-a")
    waiting = join_line(ledger, 0.06, "run-b")
    assert waiting.why == "held"
    assert waiting.holds == (Held("run-a", LABEL, 0.06),)

    ledger.settle(in_flight, 0.01)
    assert isinstance(ledger.reserve(0.06, "run-b", ticket=waiting.ticket), int)
    assert ledger.spent == pytest.approx(0.01)
    assert ledger.reserved == pytest.approx(0.06)


def test_calls_that_all_end_leave_nothing_held() -> None:
    ledger = Ledger(1.0)
    for hold in [take_hold(ledger, usd, "run-a") for usd in (0.1, 0.2, 0.3)]:
        ledger.settle(hold, 0.0)
    assert ledger.reserved == 0.0  # exact, with no rounding error left


def test_a_small_call_does_not_pass_a_large_one_that_came_first() -> None:
    ledger = Ledger(0.10)
    in_flight = take_hold(ledger, 0.06, "run-a")
    large = join_line(ledger, 0.08, "run-b")
    small = join_line(ledger, 0.03, "run-c")  # it would fit if it were alone
    assert small.why == "held"

    ledger.settle(in_flight, 0.0)
    assert isinstance(ledger.reserve(0.03, "run-c", ticket=small.ticket), Shortfall)
    assert isinstance(ledger.reserve(0.08, "run-b", ticket=large.ticket), int)


def test_fifty_waiters_that_all_fit_are_granted_together() -> None:
    """Only the first in line was once granted per ask, so 50 calls took 3.8 s."""
    ledger = Ledger(1.01)
    in_flight = take_hold(ledger, 1.0, "run-0")
    waiting = [join_line(ledger, 0.02, "run-1") for _ in range(51)]
    ledger.settle(in_flight, 0.0)

    # The last in line asks first. It is the one call with no room.
    results = [ledger.reserve(0.02, "run-1", ticket=w.ticket) for w in reversed(waiting)]
    assert isinstance(results[0], Shortfall)
    assert all(isinstance(result, int) for result in results[1:])


def test_a_waiter_that_asks_slowly_keeps_its_place() -> None:
    """A call that did not ask for 2 s once lost its place to a later one."""
    now = 0.0
    ledger = Ledger(0.10, clock=lambda: now)
    in_flight = take_hold(ledger, 0.10, "run-0")
    first = join_line(ledger, 0.06, "run-a")
    later = join_line(ledger, 0.06, "run-b")
    ledger.settle(in_flight, 0.0)
    now = 30.0
    assert isinstance(ledger.reserve(0.06, "run-b", ticket=later.ticket), Shortfall)
    assert isinstance(ledger.reserve(0.06, "run-a", ticket=first.ticket), int)


def test_a_hundred_slow_askers_are_served_in_order_once_the_room_frees() -> None:
    """When all calls asked slowly, each once lost its place and none was ever served."""
    now = 0.0
    ledger = Ledger(1.0, clock=lambda: now)
    in_flight = take_hold(ledger, 1.0, "run-0")
    waiting = {n: join_line(ledger, 1.0, f"run-{n}").ticket for n in range(100)}
    served: list[int] = []
    for _ in range(100):
        now += 4.0
        ledger.settle(in_flight, 0.0)
        for n in reversed(list(waiting)):  # the last in line asks first
            result = ledger.reserve(1.0, f"run-{n}", ticket=waiting[n])
            if isinstance(result, int):
                in_flight = result
                served.append(n)
                del waiting[n]
    assert served == list(range(100))


def test_a_caller_that_vanished_blocks_the_line_for_a_minute_at_most() -> None:
    now = 0.0
    ledger = Ledger(0.10, clock=lambda: now)
    in_flight = take_hold(ledger, 0.06, "run-a")
    join_line(ledger, 0.06, "run-gone")  # it never asks again
    ledger.settle(in_flight, 0.0)
    now = 59.0
    assert isinstance(ledger.reserve(0.05, "run-c"), Shortfall)
    now = 61.0
    assert isinstance(ledger.reserve(0.05, "run-c"), int)


def test_an_ended_runs_hold_counts_as_spent_until_its_cost_arrives() -> None:
    ledger = Ledger(0.10)
    hold = take_hold(ledger, 0.06, "run-a")
    join_line(ledger, 0.06, "run-a")
    ledger.close_run("run-a")
    left = Held("run-a", LABEL, 0.06, ended=True)
    assert ledger.leaked() == [left]
    assert calls_waiting(ledger) == 0

    refused = join_line(ledger, 0.06, "run-b")
    assert (refused.why, refused.ticket, refused.holds) == ("left", None, (left,))
    assert isinstance(ledger.reserve(0.03, "run-b"), int)  # the free room can still be used

    ledger.settle(hold, 0.02)
    assert ledger.leaked() == []
    assert ledger.spent == pytest.approx(0.02)


def test_a_call_further_back_in_line_is_told_to_ask_less_often() -> None:
    ledger = Ledger(0.10)
    take_hold(ledger, 0.10, "run-0")
    waiting = [join_line(ledger, 0.01, "run-1") for _ in range(60)]
    hints = [w.retry_s for w in waiting]
    assert hints[:3] == [0.25, 0.3, 0.35]
    assert hints[10] == pytest.approx(0.75)
    assert hints[59] == 2.0  # the longest

    ledger.release(cast(int, waiting[0].ticket))
    second = cast(Shortfall, ledger.reserve(0.01, "run-1", ticket=waiting[1].ticket))
    assert second.retry_s == 0.25  # it moved up to the head


# Asking the runner


@pytest.fixture
def server(tmp_path: Path) -> Iterator[ControlServer]:
    server = ControlServer(TOKEN, RecordStore(tmp_path / "r"), ledger=Ledger(0.10))
    server.start()
    server.open_run("run-1", "baseline", {"v": 1})
    yield server
    server.stop()


def test_the_server_answers_at_once_and_names_the_holds(server: ControlServer) -> None:
    """Each ask was once kept open for 2 s, so these 100 would take 200 s."""
    runner = ControlClient(server.url, TOKEN)
    in_flight = cast(int, runner.reserve("run-1", 0.06, LABEL))
    waiting = cast(Shortfall, runner.reserve("run-1", 0.06, LABEL))
    assert waiting.holds == (Held("run-1", LABEL, 0.06),)
    assert waiting.retry_s == 0.25

    started = time.monotonic()
    for _ in range(100):
        assert isinstance(runner.reserve("run-1", 0.06, LABEL, waiting.ticket), Shortfall)
    assert time.monotonic() - started < 30

    server.ledger.settle(in_flight, 0.02)
    assert isinstance(runner.reserve("run-1", 0.06, LABEL, waiting.ticket), int)


def test_a_hundred_waiting_calls_are_all_served_without_an_error(server: ControlServer) -> None:
    """Waiting calls once filled every connection, and 16 of 100 got an error."""
    in_flight = take_hold(server.ledger, 0.10, "run-0")
    deadline = time.monotonic() + 60

    def wait_for_room() -> int | Shortfall:
        runner = ControlClient(server.url, TOKEN)
        result = runner.reserve("run-1", 0.0005, LABEL)
        while isinstance(result, Shortfall) and time.monotonic() < deadline:
            time.sleep(http_gate.next_ask_s(result.retry_s))
            result = runner.reserve("run-1", 0.0005, LABEL, result.ticket)
        return result

    with ThreadPoolExecutor(100) as pool:
        calls = [pool.submit(wait_for_room) for _ in range(100)]
        while calls_waiting(server.ledger) < 100 and time.monotonic() < deadline:
            time.sleep(0.01)
        most_waiting = calls_waiting(server.ledger)
        payload = {"reservation": in_flight, "usd": 0.0}
        status, _ = ControlClient(server.url, TOKEN).request("POST", "/v1/budget/settle", payload)
    assert most_waiting == 100
    assert status == 200
    assert all(isinstance(call.result(), int) for call in calls)  # result() raises a call's error


def test_a_bad_reserve_is_a_bad_request(server: ControlServer) -> None:
    runner = ControlClient(server.url, TOKEN)
    no_number = {"run": "run-1", "usd": float("nan")}
    bad_ticket = {"run": "run-1", "usd": 0.01, "ticket": "x"}
    assert runner.request("POST", "/v1/budget/reserve", no_number)[0] == 400
    assert runner.request("POST", "/v1/budget/reserve", bad_ticket)[0] == 400
    assert runner.request("POST", "/v1/budget/release", {"ticket": "x"})[0] == 400


def test_a_budget_reply_without_its_numbers_is_a_control_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = ControlClient("http://127.0.0.1:9", TOKEN)
    monkeypatch.setattr(runner, "request", lambda *_: (200, {"ok": False}))
    with pytest.raises(ControlError, match="budget reply is not valid"):
        runner.reserve("run-1", 0.01)


def test_giving_up_a_place_in_line_never_fails_the_call() -> None:
    ControlClient("http://127.0.0.1:9", TOKEN).release(1)  # nothing listens on this port


@pytest.mark.parametrize("sent", ["soon", True])
def test_an_unreadable_hint_is_no_hint_not_a_control_error(
    monkeypatch: pytest.MonkeyPatch, sent: object
) -> None:
    runner = ControlClient("http://127.0.0.1:9", TOKEN)
    held = Shortfall("held", usd=0.01, spent=0.0, held=0.1, limit=0.1, ticket=3)
    reply = {"ok": False, **dataclasses.asdict(held), "holds": [], "retry_s": sent}
    monkeypatch.setattr(runner, "request", lambda *_: (200, reply))
    assert runner.reserve("run-1", 0.01) == held


WAITER = """
import sys, time
from scrimmage.client import ControlClient
runner, ticket = ControlClient(sys.argv[1], sys.argv[2]), None
while True:
    ticket = runner.reserve("run-1", 0.06, "model:openai", ticket).ticket
    time.sleep(0.1)
"""


@pytest.mark.slow
def test_a_waiter_killed_mid_wait_is_never_granted_a_hold(server: ControlServer) -> None:
    """The server once granted a dead waiter money when the call in flight ended."""
    in_flight = take_hold(server.ledger, 0.06, "run-0")
    waiter = subprocess.Popen([sys.executable, "-c", WAITER, server.url, TOKEN])
    deadline = time.monotonic() + 60
    while calls_waiting(server.ledger) == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    waiter.kill()
    waiter.wait()
    assert calls_waiting(server.ledger) == 1

    server.close_run("run-1")
    assert calls_waiting(server.ledger) == 0
    server.ledger.settle(in_flight, 0.0)
    time.sleep(0.3)  # time for a late grant to show
    assert server.ledger.reserved == 0.0


# How often a waiting call asks


def test_the_gate_pauses_as_long_as_the_runners_hint_says(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = Budget(limit=0.004)
    take_hold(budget.ledger, 0.003, "run-other")
    for _ in range(10):
        join_line(budget.ledger, 0.002, "run-other")
    install(make_plan(budget=0.004), budget)
    clock = Clock(monkeypatch)
    http_gate.JITTER.seed(1)
    with pytest.raises(ScrimmageRefused):
        client().post(URL, json=BODY)

    hint = 0.75  # what the runner tells a call with ten ahead of it
    pauses = clock.pauses[:30]  # the end of the 30 s wait cuts only later ones short
    assert len(pauses) == 30
    # Spread over the upper half of the hint, so calls that started together drift apart.
    assert hint * 0.5 <= min(pauses) < hint * 0.6
    assert hint * 0.9 < max(pauses) <= hint
    assert calls_waiting(budget.ledger) == 10  # it kept one place and gave it back


@pytest.mark.parametrize("hint", [None, 0.0, -1.0, float("nan"), 2.5])
def test_no_hint_or_a_bad_one_pauses_a_jittered_quarter_second(hint: float | None) -> None:
    """A zero or NaN hint once gave no pause, so the call asked back to back."""
    pauses = [http_gate.next_ask_s(hint) for _ in range(200)]
    assert min(pauses) >= 0.125
    assert max(pauses) <= 0.25


def test_the_jitter_leaves_the_programs_own_random_sequence_alone() -> None:
    random.seed(1234)
    expected = random.random()
    random.seed(1234)
    http_gate.next_ask_s(1.0)
    assert random.random() == expected


FORK = """
import os
from scrimmage import http_gate
read, write = os.pipe()
if os.fork() == 0:
    os.write(write, str(http_gate.next_ask_s(1.0)).encode())
    os._exit(0)
os.wait()
print(os.read(read, 64).decode(), http_gate.next_ask_s(1.0))
"""


@pytest.mark.slow
def test_a_forked_child_jitters_apart_from_its_parent() -> None:
    result = subprocess.run(
        [sys.executable, "-c", FORK], capture_output=True, text=True, timeout=60, check=True
    )
    child, parent = result.stdout.split()
    assert child != parent


# A call that waits


def test_a_call_waits_for_a_slow_call_in_another_run_and_goes_through(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = Budget(limit=0.004)
    in_flight = take_hold(budget.ledger, 0.003, "run-other")
    sink, _ = install(make_plan(budget=0.004, time_limit_s=60.0), budget)
    clock = Clock(monkeypatch, 40.0, lambda: budget.ledger.settle(in_flight, 0.0001))
    assert client().post(URL, json=BODY).status_code == 200
    assert clock.waited >= 40.0
    assert sink.lines[0]["action"] == "real"
    assert "reason" not in sink.lines[0]


@pytest.mark.parametrize(
    ("own_hold", "other_hold", "time_limit", "elapsed", "longest_wait"),
    [
        # The run's own calls keep the call out, so it may be waiting on itself.
        (0.004, 0.0, 120.0, 0.0, 30.0),
        (0.004, 0.001, 120.0, 0.0, 30.0),
        (0.004, 0.0, 10.0, 4.0, 3.0),  # half of the time left
        # Another run's calls keep it out.
        (0.0, 0.004, 120.0, 0.0, 110.0),
        (0.001, 0.004, 120.0, 0.0, 110.0),
        (0.0, 0.004, 120.0, 50.0, 60.0),  # the program took 50 s to start
        (0.0, 0.004, 10.0, 0.0, 9.0),  # a tenth of a short limit is left
        (0.0, 0.004, 120.0, 115.0, 0.0),
    ],
)
def test_a_call_that_never_gets_room_is_refused_after_its_longest_wait(
    gated: None,
    monkeypatch: pytest.MonkeyPatch,
    own_hold: float,
    other_hold: float,
    time_limit: float,
    elapsed: float,
    longest_wait: float,
) -> None:
    budget = Budget(limit=0.006)
    take_hold(budget.ledger, own_hold, "run-1")
    take_hold(budget.ledger, other_hold, "run-other")
    plan = make_plan(budget=0.006, time_limit_s=time_limit, elapsed_s=elapsed)
    sink, _ = install(plan, budget)
    clock = Clock(monkeypatch)
    with pytest.raises(ScrimmageRefused):
        client().post(URL, json=BODY)
    # The run's age is on the real clock, so a second is allowed for a loaded machine.
    assert clock.waited == pytest.approx(longest_wait, abs=1.0)
    numbers = cast(dict[str, object], sink.lines[0]["budget"])
    assert numbers["waited_ms"] == round(clock.waited * 1000)


@pytest.mark.parametrize(
    ("run", "named", "advice"),
    [
        ("run-1", "in this run", "a stream left open, or not read to its end, keeps its hold"),
        ("run-other", "in run-other", "lower [agent] parallel"),
    ],
)
def test_a_call_refused_after_its_wait_names_the_hold_and_the_fix(
    gated: None, monkeypatch: pytest.MonkeyPatch, run: str, named: str, advice: str
) -> None:
    budget = Budget(limit=0.004)
    take_hold(budget.ledger, 0.003, run)
    sink, _ = install(make_plan(budget=0.004), budget)
    Clock(monkeypatch)
    with pytest.raises(ScrimmageRefused) as refused:
        client().post(URL, json=BODY)
    message = str(refused.value)
    assert "$0.0000 is spent and $0.0030 is held by calls in flight" in message
    assert f"of a budget of $0.004 (model:openai {named} $0.0030)" in message
    assert advice in message
    assert calls_waiting(budget.ledger) == 0

    line = sink.lines[0]
    assert line["reason"] == "budget_held"
    numbers = cast(dict[str, object], line["budget"])
    assert (numbers["held"], numbers["limit"]) == (0.003, 0.004)
    assert numbers["own"] is (run == "run-1")
    assert numbers["holds"] == [{"run": run, "label": LABEL, "usd": 0.003, "ended": False}]


def test_a_sync_wait_interrupted_gives_back_its_ticket(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's next call once waited 53 s behind the interrupted one, then was refused."""
    budget = Budget(limit=0.004)
    in_flight = take_hold(budget.ledger, 0.003, "run-other")
    sink, _ = install(make_plan(budget=0.004), budget)

    def tool_timeout() -> None:
        raise TimeoutError

    clock = Clock(monkeypatch, 0.6, tool_timeout)
    with pytest.raises(TimeoutError):
        client().post(URL, json=BODY)
    assert calls_waiting(budget.ledger) == 0
    assert "TimeoutError" in str(sink.lines[0]["error"])
    assert sink.lines[0]["cost_usd"] == 0.0

    budget.ledger.settle(in_flight, 0.0001)
    clock.pauses.clear()
    assert client().post(URL, json=BODY).status_code == 200
    assert clock.pauses == []


def test_an_async_call_waits_without_blocking_the_loop(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = Budget(limit=0.004)
    in_flight = take_hold(budget.ledger, 0.003, "run-other")
    install(make_plan(budget=0.004), budget)
    clock = Clock(monkeypatch)

    async def end_the_call_in_flight() -> None:
        await asyncio.sleep(0.6)
        budget.ledger.settle(in_flight, 0.0)

    async def main() -> int:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as session:
            calls = asyncio.gather(session.post(URL, json=BODY), end_the_call_in_flight())
            response, _ = await asyncio.wait_for(calls, timeout=60)
            return response.status_code

    assert asyncio.run(main()) == 200
    assert clock.pauses == []  # it never used time.sleep, which would block the loop


def test_a_task_cancelled_while_it_waits_stops_and_gives_up_its_ticket(gated: None) -> None:
    budget = Budget(limit=0.004)
    take_hold(budget.ledger, 0.003, "run-other")
    sink, _ = install(make_plan(budget=0.004), budget)

    async def main() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as session:
            task = asyncio.create_task(session.post(URL, json=BODY))
            while calls_waiting(budget.ledger) == 0 and not task.done():
                await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(main())
    assert calls_waiting(budget.ledger) == 0
    assert budget.ledger.reserved == pytest.approx(0.003)  # only the other run's hold
    assert "CancelledError" in str(sink.lines[0]["error"])


# A call that waiting cannot help


@pytest.mark.parametrize(
    ("limit", "spent", "request_settings", "why"),
    [
        (0.004, 0.003, {}, "$0.0030 is spent of $0.004, so $0.0010 is left"),
        (0.002, 0.0, {}, "is above the whole budget, $0.002, so it can never fit"),
        (0.002, 0.0, {"max_tokens": 5000}, "the request's max_tokens (5000) sets its output hold"),
    ],
    ids=["too little left", "can never fit", "can never fit its own max_tokens"],
)
def test_a_call_that_waiting_cannot_help_is_refused_at_once(
    gated: None,
    monkeypatch: pytest.MonkeyPatch,
    limit: float,
    spent: float,
    request_settings: dict[str, int],
    why: str,
) -> None:
    budget = Budget(limit=limit)
    budget.ledger.spent = spent
    sink, _ = install(make_plan(budget=limit), budget)
    clock = Clock(monkeypatch)
    with pytest.raises(ScrimmageRefused, match=re.escape(why)):
        client().post(URL, json={**BODY, **request_settings})
    assert clock.pauses == []
    assert budget.ledger.reserved == 0.0
    assert sink.lines[0]["reason"] == "budget"


def test_a_hold_left_by_an_ended_run_refuses_at_once_and_is_named(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = Budget(limit=0.004)
    take_hold(budget.ledger, 0.003, "run-dead")
    budget.ledger.close_run("run-dead")
    sink, _ = install(make_plan(budget=0.004), budget)
    clock = Clock(monkeypatch)
    with pytest.raises(ScrimmageRefused) as refused:
        client().post(URL, json=BODY)
    assert clock.pauses == []
    message = str(refused.value)
    assert "left by run-dead, which ended while still holding" in message
    assert "waiting cannot help" in message
    assert "waiting on itself" not in message
    assert "lower [agent] parallel" not in message
    assert sink.lines[0]["reason"] == "budget"
    numbers = cast(dict[str, object], sink.lines[0]["budget"])
    assert numbers["holds"] == [{"run": "run-dead", "label": LABEL, "usd": 0.003, "ended": True}]


def test_a_wait_ends_at_once_when_the_run_in_the_way_is_killed(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = Budget(limit=0.004)
    take_hold(budget.ledger, 0.003, "run-other")
    sink, _ = install(make_plan(budget=0.004), budget)
    clock = Clock(monkeypatch, 5.0, lambda: budget.ledger.close_run("run-other"))
    with pytest.raises(ScrimmageRefused, match="left by run-other"):
        client().post(URL, json=BODY)
    assert 5.0 <= clock.waited < 6.0
    numbers = cast(dict[str, object], sink.lines[0]["budget"])
    assert numbers["waited_ms"] == round(clock.waited * 1000)


# A whole test, with budgets of a few gpt-4o-mini calls that each hold about $0.0025


def set_agent(project: Project, function: str, settings: str) -> None:
    project.edit('function = "acme.agent:answer"', f'function = "{function}"\n{settings}')
    project.edit(EXAMPLE_FAULT, "")


@pytest.mark.slow
def test_parallel_runs_whose_holds_overlap_all_answer(project: Project, fake_openai: Fake) -> None:
    settings = "runs = 4\nparallel = 4\nmax_cost_usd = 0.006"
    set_agent(project, "acme.rag:answer_streamed_slowly", settings)
    result = project.test(fake_openai(["chat_stream_usage"]))
    assert result.finished, result.out
    assert [s["outcome"] for s in result.summaries()] == ["answered"] * 4
    assert "could not be reserved" not in result.out


@pytest.mark.slow
def test_many_async_calls_to_a_host_name_all_answer_under_a_tight_budget(
    project: Project, fake_openai: Fake
) -> None:
    """Waiting calls once held the threads that asyncio also needs to look up host names."""
    set_agent(project, "acme.rag:answer_many_async", "runs = 1\nmax_cost_usd = 0.006")
    fake_host = '{host = "127.0.0.1", provider = "openai"}'
    project.edit(fake_host, f"{fake_host}, {fake_host.replace('127.0.0.1', 'localhost')}")
    result = project.test(fake_openai(["chat_stream_usage"]))
    assert [s["outcome"] for s in result.summaries()] == ["answered"], result.out
    assert result.summaries()[0]["answer"] == " ".join(["Hello"] * 16)
    model_calls = [line for line in result.records()[0] if line.get("kind") == "model"]
    assert len(model_calls) == 16
    assert not any(line.get("error") for line in model_calls)


SHORT_WAIT_AGENT = """
from scrimmage import http_gate
from acme.rag import answer_holding_a_stream as answer
http_gate.BUDGET_WAIT_S = 1.0
"""


@pytest.mark.slow
def test_a_stream_held_open_across_a_second_call_ends_in_a_clear_stop(
    project: Project, fake_openai: Fake
) -> None:
    (project.root / "acme" / "short_wait.py").write_text(SHORT_WAIT_AGENT)
    set_agent(project, "acme.short_wait:answer", "runs = 1\nmax_cost_usd = 0.004")
    result = project.test(fake_openai(["chat_stream_usage"]))
    assert result.code == 2, result.out
    assert [s["outcome"] for s in result.summaries()] == ["not reserved"]
    assert "test mistake: a model call could not be reserved" in result.out
    assert "was held by calls in flight (model:openai in run-" in result.out
    assert "close a stream before the next call" in result.out
    waited = re.search(r"after a wait of (\d+)s for calls in flight", result.out)
    assert waited, result.out
    assert 1 <= int(waited[1]) < 30  # a loaded machine can stretch the 1 s


@pytest.mark.slow
def test_a_run_killed_with_a_hold_leaves_it_held_and_the_report_says_so(
    project: Project, fake_openai: Fake
) -> None:
    set_agent(project, "acme.rag:answer_killed_holding", "runs = 1")
    result = project.test(fake_openai(["chat_stream_usage"]))
    assert re.search(r"warning: run-\w+ ended with model:openai still holding \$0\.00", result.out)


RUN_TIMEOUT_S = 600.0
MARGIN_S = 60.0  # wide, so a slow machine still makes the call before the run's time is up
SLOW_START_AGENT = f"""
from scrimmage import http_gate
from acme.rag import answer_streamed_slowly as answer
http_gate.RUN_MARGIN_S = {MARGIN_S}
"""


@pytest.mark.slow
@pytest.mark.parametrize(
    ("time_left_to_wait", "reply_delay"),
    [(0.0, 0.0), (4.0, 5.0)],
    ids=["slow start", "slow start and a slow reply that uses up the rest"],
)
def test_a_slow_start_up_leaves_no_wait_past_the_runners_limit(
    project: Project,
    fake_openai: Fake,
    monkeypatch: pytest.MonkeyPatch,
    time_limit: TimeLimit,
    time_left_to_wait: float,
    reply_delay: float,
) -> None:
    """The time a program took to load was once not counted, so its call waited too long
    and the run read "timed out" and not "not reserved"."""
    send_plan = ControlServer._plan
    reserve = Ledger.reserve
    asks: list[str] = []

    def send_plan_to_an_old_run(server: ControlServer, run: str) -> tuple[int, dict[str, object]]:
        take_hold(server.ledger, 0.003, "run-other")
        age = RUN_TIMEOUT_S - MARGIN_S - time_left_to_wait
        server.runs[run].opened = time.monotonic() - age
        reply = send_plan(server, run)
        time.sleep(reply_delay)
        return reply

    def count_asks(ledger: Ledger, usd: float, run: str, *rest: object) -> int | Shortfall:
        if run != "run-other":
            asks.append(run)
        return reserve(ledger, usd, run, *rest)  # type: ignore[arg-type]

    monkeypatch.setattr(ControlServer, "_plan", send_plan_to_an_old_run)
    monkeypatch.setattr(Ledger, "reserve", count_asks)
    time_limit.at(lambda: len(asks) > 1)  # a call that waits is out of time when it asks again

    (project.root / "acme" / "slow_start.py").write_text(SLOW_START_AGENT)
    settings = f"runs = 1\nmax_cost_usd = 0.004\nrun_timeout = {RUN_TIMEOUT_S:g}"
    set_agent(project, "acme.slow_start:answer", settings)
    result = project.test(fake_openai([]))
    assert result.code == 2, result.out
    assert [s["outcome"] for s in result.summaries()] == ["not reserved"], result.out
    assert "test mistake: a model call could not be reserved" in result.out
    assert len(asks) == 1


# What the report advises


def config_agent(parallel: int) -> Agent:
    loaded = config.load(Path(__file__).parent / "example" / "scrimmage.toml").agent
    return dataclasses.replace(loaded, parallel=parallel)


HOLD = {"run": "run-7", "label": LABEL, "usd": 0.08, "ended": False}
IN_FLIGHT = {"usd": 0.03, "spent": 0.0001, "held": 0.08, "limit": 0.1, "holds": [HOLD]}
TOO_BIG = {"usd": 0.0589, "spent": 0.0, "held": 0.0, "limit": 0.05}
TOO_LITTLE_LEFT = {"usd": 0.776, "spent": 3.2431, "held": 0.01, "limit": 4, "holds": [HOLD]}


@pytest.mark.parametrize(
    ("numbers", "parallel", "expected", "not_expected"),
    [
        pytest.param(
            {**IN_FLIGHT, "spent": 0.1003},
            2,
            ["the budget of $0.1 was reached: $0.1003 was spent"],
            ["could not be reserved"],
            id="the money is spent",
        ),
        pytest.param(
            {**IN_FLIGHT, "waited_ms": 30000},
            2,
            [
                "it could cost up to $0.0300, $0.0001 was spent and $0.0800 was held by calls in "
                "flight (model:openai in run-7 $0.0800), of a budget of $0.1, "
                "after a wait of 30s for calls in flight",
                "reserve_output_tokens (4096)",
                "lower [agent] parallel",
            ],
            ["was reached", "close a stream", "one call's hold"],
            id="other runs hold it",
        ),
        pytest.param(
            IN_FLIGHT,
            1,
            ["reserve_output_tokens (4096)", "raise [agent] max_cost_usd"],
            ["parallel"],
            id="one run at a time",
        ),
        pytest.param(
            {**IN_FLIGHT, "own": True},
            2,
            ["close a stream before the next call"],
            ["parallel", "one call's hold"],
            id="the run itself holds it",
        ),
        pytest.param(
            {**IN_FLIGHT, "holds": [{**HOLD, "ended": True}]},
            2,
            ["left by run-7, which ended while still holding", "a run killed during a call"],
            ["parallel"],
            id="a killed run left it held",
        ),
        pytest.param(
            {**TOO_BIG, "own": True},
            2,
            [
                "one call's hold, $0.0589, is above the whole budget, $0.05, so it can never fit",
                "set max_tokens on the request",
                "reserve_output_tokens (4096)",
                "raise [agent] max_cost_usd",
            ],
            ["in flight", "close a stream", "parallel"],
            id="the call can never fit",
        ),
        pytest.param(
            {**TOO_BIG, "max_tokens": 100},
            2,
            [
                "so it can never fit",
                "the request's max_tokens (100) sets its output hold: lower max_tokens, ",
                "[agent] max_reply_tokens",
                "[agent] hold_output_tokens",
                "raise [agent] max_cost_usd",
            ],
            ["reserve_output_tokens"],
            id="the call can never fit its own max_tokens",
        ),
        pytest.param(
            {**TOO_BIG, "usd": 0.05},
            2,
            ["it could cost up to $0.0500"],
            ["one call's hold"],
            id="the call fits exactly",
        ),
        pytest.param(
            {**TOO_LITTLE_LEFT, "own": True},
            2,
            [
                "less than one call's hold: $3.2431 is spent of $4, so $0.7569 is left",
                "this call's hold is $0.7760",
                "reserve_output_tokens (4096)",
                "max_reply_tokens",
                "raise [agent] max_cost_usd",
            ],
            ["close a stream", "own calls", "parallel"],
            id="too little is left",
        ),
        pytest.param(
            {**TOO_LITTLE_LEFT, "max_tokens": 100},
            2,
            ["less than one call's hold", "lower the request's max_tokens (100)"],
            ["reserve_output_tokens", "parallel"],
            id="too little is left for its own max_tokens",
        ),
    ],
)
def test_the_report_says_why_the_call_did_not_fit_and_what_to_change(
    numbers: dict[str, object], parallel: int, expected: list[str], not_expected: list[str]
) -> None:
    line = budget_line("budget_held", numbers, config_agent(parallel))
    for text in expected:
        assert text in line
    for text in not_expected:
        assert text not in line


def test_the_report_takes_its_numbers_from_the_run_that_stopped_the_test() -> None:
    no_room: dict[str, object] = {"spent": 0.01}
    waited: dict[str, object] = {"spent": 0.02}
    results = [
        RunResult("run-1", None, "not reserved", None, None, {}),  # type: ignore[arg-type]
        RunResult("run-2", None, "not reserved", None, None, {}),  # type: ignore[arg-type]
    ]
    results[0].budget_reason, results[0].budget = "budget", no_room
    results[1].budget_reason, results[1].budget = "budget_held", waited
    assert stop_numbers(results, "budget_held") == waited
    assert stop_numbers(results, "no_price") is None


def test_a_runs_budget_refusal_is_found_after_another_refusal() -> None:
    other: dict[str, object] = {"action": "refused", "reason": "unlisted"}
    budget: dict[str, object] = {"action": "refused", "reason": "budget_held", "budget": {}}
    assert budget_refusal([other, budget]) == budget
