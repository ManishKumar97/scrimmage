"""A line put after a run's last batch is refused, so its notice is told on stderr instead."""

import contextvars
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scrimmage import state, ungated
from scrimmage.client import RunSender, Sender
from scrimmage.plan import Plan
from scrimmage.state import LATE_TOLD_MAX, REPORT_MAX
from service_harness import Service, eventually
from service_harness import service as make_service

PROC: dict[str, object] = {"host": "h", "pid": 1, "started": "2026-11-29T00:00:00Z"}

pytestmark = pytest.mark.design("service.late_notice")


@pytest.fixture
def svc(tmp_path: Path) -> Iterator[Service]:
    yield from make_service(tmp_path / "records")


def a_sender(svc: Service) -> tuple[str, RunSender]:
    name = svc.open()
    svc.client.claim(name, PROC)
    sender = RunSender(svc.client, name, PROC)
    sender.plan_of = lambda: {"run": name}  # a claimed run's last batch names its plan
    return name, sender


def line(name: str, i: int) -> dict[str, object]:
    return {
        "v": 1,
        "run": name,
        "test": "t",
        "row": "baseline",
        "seq": i,
        "proc": PROC,
        "notice": "newer_version",
        "library": "httpx",
        "message": f"line {i}",
    }


def made_of(svc: Service, name: str) -> int:
    """The line count the run's last batch carried."""
    return next(iter(svc.server.runs[name].made.values()))


def kept(svc: Service, name: str) -> list[int]:
    return [int(str(x["seq"])) for x in svc.closed(name) if x.get("message", "").startswith("line")]


def test_a_put_after_the_last_batch_says_false_and_is_in_no_record(svc: Service) -> None:
    name, sender = a_sender(svc)
    assert sender.put(line(name, 1)) is True
    sender.close()
    assert sender.put(line(name, 2), keep=True) is False
    assert sender.put(line(name, 3)) is False
    assert kept(svc, name) == [1]
    assert made_of(svc, name) == 1


def test_a_put_while_the_last_batch_is_in_flight_says_false_and_is_in_no_record(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    name, sender = a_sender(svc)
    assert sender.put(line(name, 1)) is True
    request = svc.client.request
    in_flight, go = threading.Event(), threading.Event()

    def held(method: str, path: str, body: Any = None, **kwargs: Any) -> Any:
        if path == "/v1/records" and "made" in body:
            in_flight.set()
            assert go.wait(10)
        return request(method, path, body, **kwargs)

    monkeypatch.setattr(svc.client, "request", held)
    closing = threading.Thread(target=sender.close)
    closing.start()
    assert in_flight.wait(10)
    assert sender.put(line(name, 2), keep=True) is False  # the batch is built: no room in it
    go.set()
    closing.join(10)
    assert kept(svc, name) == [1]
    assert made_of(svc, name) == 1


@pytest.mark.parametrize("keep", [False, True])
def test_every_put_that_says_true_is_in_the_record_and_none_that_says_false_is(
    svc: Service, keep: bool
) -> None:
    """Putters race the close: a line is in the record if and only if its put said True, and
    the count the last batch carries is the number that said True."""
    name, sender = a_sender(svc)
    accepted: list[int] = []
    refused: list[int] = []
    lock = threading.Lock()
    started = threading.Barrier(5)

    def putter(base: int) -> None:
        started.wait(10)
        for i in range(base, base + 400):
            taken = sender.put(line(name, i), keep=keep)
            with lock:
                (accepted if taken else refused).append(i)

    threads = [threading.Thread(target=putter, args=(n * 1000,)) for n in range(4)]
    for thread in threads:
        thread.start()
    started.wait(10)
    sender.close()
    for thread in threads:
        thread.join(20)
    in_record = kept(svc, name)
    assert sorted(in_record) == sorted(accepted)
    assert not set(in_record) & set(refused)
    assert made_of(svc, name) == len(accepted)


def a_run_with_a_closed_sender(svc: Service) -> tuple[str, state.RunState]:
    name, sender = a_sender(svc)
    plan = Plan(name, "t", "baseline", (), (), (), (), 60.0)
    run = state.RunState(plan, sender, [], blobs=sender, process=svc.process)
    svc.process.register(run)
    sender.close()
    svc.closed(name)
    return name, run


def joined(run: state.RunState) -> contextvars.Context:
    context = contextvars.copy_context()
    context.run(state.SLOT.set, state.Joined(run.name, run))
    return context


def test_a_notice_for_a_run_whose_last_batch_is_sent_is_told_on_stderr_not_the_record(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    name, run = a_run_with_a_closed_sender(svc)
    joined(run).run(svc.process.notice, "newer_version", "httpx", "httpx 9.0 is newer than tested")
    assert "scrimmage: httpx 9.0 is newer than tested" in capsys.readouterr().err
    assert [x["notice"] for x in svc.process.report] == ["newer_version"]
    assert not [x for x in svc.store.lines(name) if x.get("notice")]


def test_an_ungated_request_after_the_last_batch_is_told_on_stderr_once(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    name, run = a_run_with_a_closed_sender(svc)
    observer = ungated.Observer(svc.process)
    for _ in range(3):
        joined(run).run(observer.observe, "requests", "api.acme.com", "POST")
    err = capsys.readouterr().err
    assert err.count("requests sent a POST request to api.acme.com around the gate") == 1
    assert [x["notice"] for x in svc.process.report] == ["ungated"]
    assert not [x for x in svc.store.lines(name) if x.get("notice")]


def test_a_notice_for_an_open_run_is_in_its_record_and_not_on_stderr(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    name, sender = a_sender(svc)
    plan = Plan(name, "t", "baseline", (), (), (), (), 60.0)
    run = state.RunState(plan, sender, [], blobs=sender, process=svc.process)
    run.proc = PROC
    svc.process.register(run)
    joined(run).run(svc.process.notice, "newer_version", "httpx", "httpx 9.0 is newer than tested")
    sender.close()
    eventually(lambda: svc.server.runs[name].made)
    assert [x["notice"] for x in svc.store.lines(name) if x.get("notice") == "newer_version"]
    assert "is newer than tested" not in capsys.readouterr().err
    assert svc.process.report == []


@pytest.mark.parametrize(
    "tell",
    [
        lambda run: run.notice("mock_type", "scrimmage", "a mock has a note", extra={"mock": 0}),
        lambda run: run.notice("structure", "scrimmage", "a gate cannot work"),
        lambda run: run.newer_version("httpx", (9, 0), ((0, 20), (0, 28))),
    ],
    ids=["mock_type", "structure", "newer_version"],
)
def test_any_gate_notice_after_the_last_batch_reaches_stderr_and_not_the_record(
    svc: Service, capsys: pytest.CaptureFixture[str], tell: Any
) -> None:
    name, run = a_run_with_a_closed_sender(svc)
    tell(run)
    err = capsys.readouterr().err
    assert err.startswith("scrimmage: ") and len(svc.process.report) == 1, err
    assert not [x for x in svc.store.lines(name) if x.get("notice")]


def test_a_call_that_finishes_after_the_last_batch_is_on_stderr_once_and_not_in_the_record(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    name, sender = a_sender(svc)
    plan = Plan(name, "t", "baseline", (), (), (), (), 60.0)
    run = state.RunState(plan, sender, [], blobs=sender, process=svc.process)
    run.proc = PROC
    svc.process.register(run)
    started = [run.begin("get_order", {}), run.begin("get_order", {}), run.begin("other", {})]
    sender.close()  # the run's record closes while the calls are in flight
    svc.closed(name)
    for step in started:
        run.finish(step, result="late")
    err = capsys.readouterr().err
    assert err.count("a call to tool:get_order (refused) finished after") == 1, err
    assert err.count("a call to tool:other (refused) finished after") == 1, err
    assert not [x for x in svc.store.lines(name) if x.get("call")]


def test_the_startup_report_stays_small_over_many_runs_with_late_notices(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    """A long-lived service: each of thousands of runs tells the same late notice and call.
    The probe reply that carries the report is read up to PROBE_MAX, so it must not grow."""
    process = svc.process
    for i in range(3000):
        process.unattached("ungated", "requests", "requests sent a GET request", run=f"run-{i}")
        process.late_call(f"run-{i}", "tool:get_order", "real")
    for i in range(300):  # and notices that are all different
        process.unattached("structure", "scrimmage", f"a distinct mistake {i}")
    capsys.readouterr()
    notices = process.notices()
    assert len(json.dumps(notices)) < 20_000
    assert len(process.report) <= REPORT_MAX and len(process.late_told) <= LATE_TOLD_MAX
    assert [x["notice"] for x in notices].count("ungated") == 1
    assert notices[-1]["notice"] == "more"


def test_a_child_whose_batch_the_runner_refuses_as_closed_tells_its_lines_once(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    """A subprocess sends each line as it is made. The run has closed, so the runner answers
    409 run_closed: its notice and call lines are told on its stderr, and not kept to resend."""
    name = "run-child"
    svc.server.open_run(name, "baseline", {}, service=False)
    plan = Plan(name, "t", "baseline", (), (), (), (), 60.0)
    sender = Sender(svc.client, name, PROC, eager=True)
    run = state.RunState(plan, sender, [], blobs=sender, process=svc.process)
    run.proc = PROC
    sender.on_lost = run.lost
    run.notice("newer_version", "httpx", "httpx 9.0 is newer than tested")
    svc.server.close_run(name)
    run.notice("structure", "scrimmage", "a gate cannot work")
    step = run.begin("get_order", {})
    run.finish(step, result="x")
    run.finish(run.begin("get_order", {}), result="y")
    err = capsys.readouterr().err
    assert err.count("a gate cannot work (in run run-child)") == 1, err
    assert err.count("a call to tool:get_order (refused) finished after") == 1, err
    assert sender.unsent == []


def test_a_closed_stderr_does_not_raise_in_the_agents_call(svc: Service) -> None:
    class Shut:
        def write(self, text: str) -> int:
            raise ValueError("I/O operation on closed file")

        def flush(self) -> None:
            raise ValueError("I/O operation on closed file")

    import sys

    was = sys.stderr
    sys.stderr = Shut()  # type: ignore[assignment]
    try:
        svc.process.unattached("structure", "scrimmage", "a gate cannot work")
    finally:
        sys.stderr = was
    assert [x["notice"] for x in svc.process.report] == ["structure"]


def test_a_plain_sender_takes_lines_after_a_flush_and_none_after_close(svc: Service) -> None:
    """A script or function: flush is also called before the program stops, and the lines
    made after it still go; close is the exit, after which nothing is sent."""
    name = "run-plain"
    svc.server.open_run(name, "baseline", {}, service=False)
    sender = Sender(svc.client, name, PROC)
    assert sender.put(line(name, 1)) is True
    sender.flush()
    assert sender.put(line(name, 2)) is True
    sender.close()
    assert sender.put(line(name, 3), keep=True) is False
    assert sender.put(line(name, 4)) is False
    eventually(lambda: svc.server.runs[name].made)
    assert kept(svc, name) == [1, 2]
    assert made_of(svc, name) == 2
