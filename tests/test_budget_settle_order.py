"""The real cost of a finished model call counts before the next call is checked."""

import contextlib
import threading
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import httpx2
import pytest

from scrimmage import http_gate, state
from scrimmage.budget import Ledger
from scrimmage.client import (
    CAP,
    SETTLES_PER_RESERVE,
    ControlClient,
    ControlError,
    RunSender,
    Sender,
    never_wait,
)
from scrimmage.control import ControlServer
from scrimmage.errors import ScrimmageRefused
from scrimmage.records import RecordStore
from test_http_gate import Post, gated, make_plan, sync_and_async

__all__ = ["gated"]  # the fixture, used by name

LIMIT = 0.0045
REPLY = {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5000}}
REPLY_COST = (10 * 0.15 + 5000 * 0.60) / 1e6  # gpt-4o-mini, far more than a call holds


class Run(NamedTuple):
    ledger: Ledger
    control: ControlServer
    client: ControlClient
    sender: Sender


@pytest.fixture
def run(tmp_path: Path) -> Iterator[Run]:
    """A run whose sender thread never starts, so each test decides when a cost is sent."""
    token = "d" * 64
    ledger = Ledger(LIMIT)
    control = ControlServer(token, RecordStore(tmp_path / "records"), ledger=ledger)
    control.start()
    control.open_run("run-1", "baseline", {"v": 1})
    client = ControlClient(control.url, token)
    yield Run(ledger, control, client, Sender(client, "run-1"))
    control.stop()


def finish_call(run: Run, cost: float) -> int:
    """Hold money for a call, queue its real cost and return its reservation."""
    reservation = run.ledger.reserve(0.00001, "run-1")
    assert isinstance(reservation, int)
    run.sender.put_settle(reservation, cost)
    return reservation


def queued(run: Run) -> list[object]:
    return [cost["reservation"] for cost in run.sender.settles]


# The agent makes one call at a time.


@sync_and_async
def test_each_call_is_checked_against_the_real_cost_of_the_calls_before_it(
    gated: None, run: Run, post: Post
) -> None:
    requests: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json=REPLY)

    agent = state.RunState(make_plan(budget=LIMIT, reserve_output_tokens=64), run.sender, [])
    state.install(agent)
    http_gate.patch(httpx2, http_gate.Context(agent, run.client, run.sender, list[str]().append))

    post(answer)
    post(answer)
    with pytest.raises(ScrimmageRefused, match="the test's budget cannot cover this call"):
        post(answer)
    assert len(requests) == 2
    assert run.ledger.spent == pytest.approx(2 * REPLY_COST)
    assert len(run.client.trips) == 3  # each cost went with the next check, not on its own


# A cost that does not reach the runner is kept.


def server_error(*_: object) -> tuple[int, dict[str, object]]:
    return 503, {"error": "busy"}


def unreachable(*_: object) -> tuple[int, dict[str, object]]:
    raise ControlError("down")


def interrupted(*_: object) -> tuple[int, dict[str, object]]:
    raise KeyboardInterrupt


def send_with_the_next_call(run: Run) -> None:
    run.client.reserve("run-1", 0.0001)


def send_from_the_sender(run: Run) -> None:
    run.sender.flush()


@pytest.mark.parametrize("send", [send_with_the_next_call, send_from_the_sender])
@pytest.mark.parametrize("failure", [server_error, unreachable, interrupted])
def test_costs_that_fail_to_send_are_kept_in_order_and_sent_again(
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    send: Callable[[Run], None],
    failure: Callable[..., tuple[int, dict[str, object]]],
) -> None:
    first, second = finish_call(run, 0.001), finish_call(run, 0.002)
    with monkeypatch.context() as patch:
        patch.setattr(run.client, "_send", failure)
        with contextlib.suppress(ControlError, KeyboardInterrupt):
            send(run)
    assert queued(run) == [first, second]
    assert run.ledger.spent == 0

    send(run)
    assert queued(run) == []
    assert run.ledger.spent == pytest.approx(0.003)
    assert all(run.client.try_slot() for _ in range(CAP))  # no failure kept a request slot


class InterruptedQueue(deque[dict[str, object]]):
    """A Ctrl-C arrives after the first cost is taken."""

    def popleft(self) -> dict[str, object]:
        if len(self) == 1:
            raise KeyboardInterrupt
        return super().popleft()


def test_an_interrupt_while_costs_are_taken_loses_none(run: Run) -> None:
    first, second = finish_call(run, 0.001), finish_call(run, 0.002)
    run.sender.settles = InterruptedQueue(run.sender.settles)
    with pytest.raises(KeyboardInterrupt):
        run.client.reserve("run-1", 0.0001)
    assert queued(run) == [first, second]


# What the runner does with the costs it gets.


def test_a_cost_sent_again_after_a_lost_reply_counts_once(run: Run) -> None:
    finish_call(run, 0.002)
    sent = list(run.sender.settles)
    run.client.reserve("run-1", 0.0001)
    run.sender.give_back_settles(sent)
    run.client.reserve("run-1", 0.0001)
    assert run.ledger.spent == pytest.approx(0.002)
    assert run.ledger.reserved == pytest.approx(0.0002)  # only the two new calls


def test_a_cost_counts_even_when_its_run_has_closed(run: Run) -> None:
    finish_call(run, 0.002)
    run.control.close_run("run-1")
    with pytest.raises(ControlError, match="run_closed"):
        run.client.reserve("run-1", 0.0001)
    assert run.ledger.spent == pytest.approx(0.002)
    assert run.ledger.reserved == 0


@pytest.mark.parametrize("bad_cost", [float("inf"), float("nan"), -1.0])
def test_an_invalid_cost_is_rejected_and_nothing_is_counted(run: Run, bad_cost: float) -> None:
    reservation = finish_call(run, 0.002)
    good = {"reservation": reservation, "usd": 0.002}
    bad = {"reservation": reservation, "usd": bad_cost}
    rejected = (400, {"error": "bad_request"})

    next_call = {"run": "run-1", "usd": 0.0001, "settles": [good, bad]}
    assert run.client.request("POST", "/v1/budget/reserve", next_call) == rejected
    assert run.client.request("POST", "/v1/budget/settle", {"run": "run-1", **bad}) == rejected
    assert run.ledger.spent == 0


def test_one_check_carries_a_limited_number_of_costs(run: Run) -> None:
    for _ in range(SETTLES_PER_RESERVE + 5):
        finish_call(run, 0.000001)
    run.client.reserve("run-1", 0.0001)
    assert len(queued(run)) == 5
    assert run.ledger.spent == pytest.approx(SETTLES_PER_RESERVE * 0.000001)


# The sender and the next call at the same time.


def test_a_forked_child_sends_a_waiting_cost_with_its_next_call(run: Run) -> None:
    run.sender.forked("a child")
    with run.sender._sending:  # another send is in progress, so the cost has to wait
        reservation = finish_call(run, 0.002)
    assert queued(run) == [reservation]
    run.client.reserve("run-1", 0.0001)
    assert queued(run) == []
    assert run.ledger.spent == pytest.approx(0.002)


class SlowCost(NamedTuple):
    sending: threading.Thread
    arrived: threading.Event
    may_count: threading.Event


def send_slowly(run: Run, reservation: int, monkeypatch: pytest.MonkeyPatch) -> SlowCost:
    """Send the queued costs, with a runner that counts this one only once the test allows it."""
    arrived, may_count = threading.Event(), threading.Event()
    settle = run.ledger.settle

    def slow_settle(number: int, cost: float) -> None:
        if number == reservation:
            arrived.set()
            may_count.wait(10)
        settle(number, cost)

    monkeypatch.setattr(run.ledger, "settle", slow_settle)
    sending = threading.Thread(target=run.sender.flush)
    sending.start()
    return SlowCost(sending, arrived, may_count)


def test_the_next_call_waits_for_a_cost_that_is_being_sent(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = send_slowly(run, finish_call(run, 0.002), monkeypatch)
    assert slow.arrived.wait(10)
    threading.Timer(0.2, slow.may_count.set).start()
    run.client.reserve("run-1", 0.0001)
    assert run.ledger.spent == pytest.approx(0.002)
    slow.sending.join(10)


def test_a_thread_that_must_not_wait_sends_the_other_costs(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    being_sent = finish_call(run, 0.001)
    finish_call(run, 0.002)
    slow = send_slowly(run, being_sent, monkeypatch)
    assert slow.arrived.wait(10)

    assert run.client.try_slot()  # such a thread is given its request slot
    with ThreadPoolExecutor(1, initializer=never_wait) as pool:
        reserve = pool.submit(run.client.run_held, lambda: run.client.reserve("run-1", 0.0001))
        assert isinstance(reserve.result(timeout=5), int)
    assert run.ledger.spent == pytest.approx(0.002)

    slow.may_count.set()
    slow.sending.join(10)
    assert run.ledger.spent == pytest.approx(0.003)


def test_costs_sent_from_many_threads_are_each_sent_once(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    reservations = [finish_call(run, 0.00001) for _ in range(50)]
    counted: list[int] = []
    settle = run.ledger.settle

    def record_settle(number: int, cost: float) -> None:
        counted.append(number)
        settle(number, cost)

    monkeypatch.setattr(run.ledger, "settle", record_settle)
    with ThreadPoolExecutor(4) as pool:
        sends = [pool.submit(run.sender.flush)]
        sends += [pool.submit(send_with_the_next_call, run) for _ in range(3)]
    for send in sends:
        send.result()
    assert sorted(counted) == reservations
    assert queued(run) == []


class EmptiedQueue(deque[dict[str, object]]):
    """Another thread takes the last cost just before this one does."""

    def popleft(self) -> dict[str, object]:
        raise IndexError


def test_the_sender_still_sends_files_when_the_next_call_took_the_last_cost(run: Run) -> None:
    run.sender.settles = EmptiedQueue([{"run": "run-1", "reservation": 1, "usd": 0.0}])
    run.sender.put_blob("a" * 64, b"x")
    run.sender.flush()
    assert run.sender.posts.empty()
    assert all(run.client.try_slot() for _ in range(CAP))


def test_a_closed_run_is_forgotten_even_when_its_last_send_fails(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender = RunSender(run.client, "run-2")
    assert run.client.senders["run-2"] is sender
    monkeypatch.setattr(run.client, "_send", interrupted)
    with pytest.raises(KeyboardInterrupt):
        sender.close()
    assert "run-2" not in run.client.senders
