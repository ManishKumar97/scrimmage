"""A line put after a run's last batch is refused, so its notice is told on stderr instead."""

import contextvars
import hashlib
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scrimmage import state, ungated
from scrimmage.client import BATCH_LINES, BATCH_S, RunSender, Sender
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


def test_telling_a_late_call_never_stops_at_the_cap(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    for i in range(LATE_TOLD_MAX + 500):
        svc.process.late_call(f"run-{i}", "tool:get_order", "real")
    err = capsys.readouterr().err
    assert err.count("finished after its record closed") == LATE_TOLD_MAX + 500
    assert len(svc.process.late_told) == LATE_TOLD_MAX
    assert ("run-0", "tool:get_order") not in svc.process.late_told  # the oldest was forgotten
    assert (f"run-{LATE_TOLD_MAX + 499}", "tool:get_order") in svc.process.late_told


def test_a_child_whose_first_line_comes_after_its_run_closed_still_tells_it(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    name = "run-child-late"
    svc.server.open_run(name, "baseline", {}, service=False)
    plan = Plan(name, "t", "baseline", (), (), (), (), 60.0)
    sender = Sender(svc.client, name, PROC, eager=True)
    run = state.RunState(plan, sender, [], blobs=sender, process=svc.process)
    run.proc = PROC
    sender.on_lost = run.lost
    svc.server.close_run(name)  # before the runner took any line from this process
    run.notice("structure", "scrimmage", "a gate cannot work")
    run.finish(run.begin("get_order", {}), result="x")
    err = capsys.readouterr().err
    assert "a gate cannot work (in run run-child-late)" in err, err
    assert "a call to tool:get_order (refused) finished after" in err, err
    assert sender.unsent == []


def test_a_run_the_runner_never_opened_answers_404_and_nothing_is_told(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    status, reply = svc.client.request(
        "POST", "/v1/records", {"run": "run-never", "lines": [line("run-never", 1)]}
    )
    assert (status, reply["error"]) == (404, "no_such_run")
    sender = Sender(svc.client, "run-never", PROC, eager=True)
    sender.on_lost = lambda lines: pytest.fail("told lines of a run that never existed")
    assert sender.put(line("run-never", 1)) is True
    assert capsys.readouterr().err == ""


def one_close_under_a_pump(svc: Service) -> None:
    name, sender = a_sender(svc)
    stop = threading.Event()
    accepted: list[int] = []

    def pump() -> None:
        while not stop.is_set():
            sender.send_some()

    def produce() -> None:
        i = 0
        while not stop.is_set():
            i += 1
            if sender.put(line(name, i), keep=True):
                accepted.append(i)
                time.sleep(0.0002)  # fast, but not past the queue, where a line is dropped
            else:
                return

    threads = [threading.Thread(target=pump), threading.Thread(target=produce)]
    for thread in threads:
        thread.start()
    threading.Event().wait(0.02)
    sender.close()
    stop.set()
    for thread in threads:
        thread.join(10)
    assert sender.unsent == []
    assert sorted(kept(svc, name)) == sorted(accepted)
    assert made_of(svc, name) == len(accepted)


def test_lines_taken_by_the_pump_during_close_are_never_posted_after_the_last_batch(
    svc: Service,
) -> None:
    """The process's sender thread sends a run's batch while the run closes. Every line a put
    accepted is in a batch before the last one, or in it: the runner never gets one after, so
    the run is never an infrastructure error."""
    for _ in range(15):
        one_close_under_a_pump(svc)


def test_the_pump_that_reaches_the_send_lock_after_close_takes_no_line_the_close_took(
    svc: Service,
) -> None:
    """The pump is about to send when close holds the lock. A line it took before the lock
    would be posted after the last batch: the runner would refuse it and the run would be
    an infrastructure error."""
    name, sender = a_sender(svc)
    entered, go = threading.Event(), threading.Event()
    real = sender._sending  # type: ignore[reportPrivateUsage]

    class Held:
        def __enter__(self) -> bool:
            if threading.current_thread().name == "pump":
                entered.set()
                assert go.wait(10)
            return real.__enter__()

        def __exit__(self, *args: object) -> None:
            real.release()

    sender._sending = Held()  # type: ignore[reportPrivateUsage,assignment]
    assert sender.put(line(name, 1)) is True
    pump = threading.Thread(target=sender.send_some, name="pump")
    pump.start()
    assert entered.wait(10)
    sender.close()
    svc.closed(name)
    svc.server.close_run(name)  # the runner has its last batch: a later one is refused
    go.set()
    pump.join(10)
    assert kept(svc, name) == [1]
    assert made_of(svc, name) == 1
    assert sender.unsent == []


def test_close_returns_while_a_thread_keeps_putting_faster_than_a_batch_goes(
    svc: Service,
) -> None:
    name, sender = a_sender(svc)
    stop = threading.Event()

    def produce() -> None:
        i = 0
        while not stop.is_set():
            i += 1
            sender.put(line(name, i))

    producer = threading.Thread(target=produce)
    producer.start()
    threading.Event().wait(0.05)
    began = time.monotonic()
    closer = threading.Thread(target=sender.close)
    closer.start()
    closer.join(90)
    took = time.monotonic() - began
    stop.set()
    producer.join(10)
    assert not closer.is_alive(), took


@pytest.mark.parametrize("how", ["flush", "close"])
def test_a_plain_senders_exit_drain_returns_while_a_thread_keeps_putting(
    svc: Service, how: str
) -> None:
    """A script's exit, a SIGTERM and an exec all flush: a thread that puts faster than a batch
    goes must not hold them up."""
    name = f"run-plain-{how}"
    svc.server.open_run(name, "baseline", {}, service=False)
    sender = Sender(svc.client, name, PROC)
    stop = threading.Event()

    def produce() -> None:
        i = 0
        while not stop.is_set():
            i += 1
            sender.put(line(name, i))

    producer = threading.Thread(target=produce)
    producer.start()
    threading.Event().wait(0.05)
    draining = threading.Thread(target=getattr(sender, how))
    draining.start()
    draining.join(90)
    stuck = draining.is_alive()
    stop.set()
    producer.join(10)
    assert not stuck


def test_a_plain_sender_sends_a_full_batch_at_once_not_at_the_end_of_the_window(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a batch already queued the sender thread posts it now. Waiting out the 100 ms window
    each time would cap it near 5,000 lines a second, and a faster producer would lose lines
    at the queue's cap. The wait is measured to the post, so a loaded box cannot fail it."""
    name = "run-full"
    svc.server.open_run(name, "baseline", {}, service=False)
    sender = Sender(svc.client, name, PROC)
    for i in range(1, BATCH_LINES + 1):
        sender.put(line(name, i))
    posted: list[float] = []
    post = sender._post  # type: ignore[reportPrivateUsage]

    def timed(lines: list[dict[str, object]], *, final: bool) -> bool:
        posted.append(time.monotonic())
        return post(lines, final=final)

    monkeypatch.setattr(sender, "_post", timed)
    began = time.monotonic()
    assert sender._send_batch(block=True) is True  # type: ignore[reportPrivateUsage]
    assert posted[0] - began < BATCH_S / 2, posted[0] - began
    assert len(svc.store.lines(name)) == BATCH_LINES


def test_a_plain_sender_with_a_trickle_still_waits_out_its_window(svc: Service) -> None:
    name = "run-trickle"
    svc.server.open_run(name, "baseline", {}, service=False)
    sender = Sender(svc.client, name, PROC)
    sender.put(line(name, 1))
    began = time.monotonic()
    assert sender._send_batch(block=True) is True  # type: ignore[reportPrivateUsage]
    assert time.monotonic() - began >= BATCH_S * 0.9


def test_an_eager_childs_lines_for_a_run_that_never_existed_are_dropped_and_counted(
    svc: Service,
) -> None:
    sender = Sender(svc.client, "run-nobody", PROC, eager=True)
    for i in range(1, 4):
        sender.put(line("run-nobody", i))
    assert sender.unsent == [] and sender.dropped == 3


def test_a_side_folder_item_refused_as_closed_is_dropped_not_sent_again(svc: Service) -> None:
    name = "run-blobs"
    svc.server.open_run(name, "baseline", {}, service=False)
    sender = Sender(svc.client, name, PROC)
    data = b"x" * 10
    assert sender.put_blob(hashlib.sha256(data).hexdigest(), data) is True
    svc.server.close_run(name)
    sender.flush()
    assert sender.unsent_posts == []


def test_a_reader_woken_by_the_last_batch_finds_every_line_of_that_batch(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """made and ended are what the runner waits for before it reads the record. Both must be
    set after the batch's lines are stored, or the reader finds the record short. The store is
    slowed so the order, not the luck of the timing, is what is tested."""
    name, sender = a_sender(svc)
    for i in range(1, 6):
        sender.put(line(name, i))
    add = svc.store.add

    def slow(run: str, lines: list[dict[str, object]]) -> int:
        threading.Event().wait(0.3)
        return add(run, lines)

    monkeypatch.setattr(svc.store, "add", slow)
    closing = threading.Thread(target=sender.close)
    closing.start()
    eventually(lambda: svc.server.runs[name].made)
    assert [x.get("seq") for x in svc.store.lines(name) if "seq" in x] == [1, 2, 3, 4, 5]
    closing.join(10)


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
