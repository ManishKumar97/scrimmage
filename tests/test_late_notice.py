"""What happens to record lines, notices and calls that come as a run ends or after it."""

import contextvars
import hashlib
import io
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scrimmage import client, state, ungated
from scrimmage.client import BATCH_LINES, BATCH_S, CAP, RunSender, Sender
from scrimmage.plan import Plan
from scrimmage.state import LATE_TOLD_MAX, REPORT_MAX
from service_harness import Service
from service_harness import service as make_service

PROC = state.this_process()


@pytest.fixture
def svc(tmp_path: Path) -> Iterator[Service]:
    yield from make_service(tmp_path / "records")


def service_sender(svc: Service) -> RunSender:
    """The sender of one run in a service."""
    name = svc.open()
    svc.client.claim(name, PROC)
    sender = RunSender(svc.client, name, PROC)
    sender.plan_of = lambda: {"run": name}
    return sender


def script_sender(svc: Service) -> Sender:
    """The sender of a script's one run."""
    svc.server.open_run("run-script", "baseline", {}, service=False)
    return Sender(svc.client, "run-script", PROC)


def run_of(svc: Service, sender: Sender) -> state.RunState:
    plan = Plan(sender.run, "t", "baseline", (), (), (), (), 60.0)
    run = state.RunState(plan, sender, [], blobs=sender, process=svc.process)
    run.proc = PROC
    sender.on_lost = run.lost
    return run


def call_inside(run: state.RunState, function: Callable[..., None], *args: object) -> None:
    """Call the function as code that belongs to the run."""
    context = contextvars.copy_context()
    context.run(state.SLOT.set, state.Joined(run.name, run))
    context.run(function, *args)


def line(sender: Sender, number: int) -> dict[str, object]:
    return {
        "v": 1,
        "run": sender.run,
        "test": "t",
        "row": "baseline",
        "seq": number,
        "proc": PROC,
        "notice": "newer_version",
        "library": "httpx",
        "message": f"line {number}",
    }


def recorded(svc: Service, sender: Sender) -> list[int]:
    """The numbers of the lines in the run's record, once its last batch has come."""
    return [x["seq"] for x in svc.closed(sender.run) if "seq" in x]


def declared_counts(svc: Service, sender: Sender) -> list[int]:
    """How many lines each process says it made. The runner uses it to find missing lines."""
    return list(svc.server.runs[sender.run].made.values())


def test_a_line_during_or_after_the_last_batch_is_refused(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender = service_sender(svc)
    request = svc.client.request
    taken_during_request: list[bool] = []

    def request_with_a_late_line(*args: Any) -> Any:
        if not taken_during_request:
            taken_during_request.append(sender.put(line(sender, 2), keep=True))
        return request(*args)

    assert sender.put(line(sender, 1)) is True
    monkeypatch.setattr(svc.client, "request", request_with_a_late_line)
    sender.close()
    assert taken_during_request == [False]
    assert sender.put(line(sender, 3)) is False
    assert sender.put(line(sender, 4), keep=True) is False
    assert recorded(svc, sender) == [1]
    assert declared_counts(svc, sender) == [1]


def test_a_script_can_add_lines_after_a_flush_but_not_after_close(svc: Service) -> None:
    sender = script_sender(svc)
    numbers = list(range(1, CAP + 2))  # one more than the requests a process may have open
    for number in numbers:
        assert sender.put(line(sender, number)) is True
        sender.flush()
    sender.close()
    assert sender.put(line(sender, 100), keep=True) is False
    assert sender.put(line(sender, 101)) is False
    assert recorded(svc, sender) == numbers
    assert declared_counts(svc, sender) == [len(numbers)]


def test_threads_that_race_the_close_lose_no_accepted_line(svc: Service) -> None:
    sender = service_sender(svc)
    svc.senders.add(sender)  # the service's own thread sends batches at the same time
    accepted: list[int] = []
    some_accepted = threading.Event()

    def put_until_refused(first: int) -> None:
        for number in range(first, first + 1000):
            if not sender.put(line(sender, number), keep=True):
                return
            accepted.append(number)
            some_accepted.set()
            time.sleep(0.001)

    threads = [threading.Thread(target=put_until_refused, args=(n * 100_000,)) for n in range(1, 5)]
    for thread in threads:
        thread.start()
    some_accepted.wait(10)
    time.sleep(2 * BATCH_S)
    sender.close()
    for thread in threads:
        thread.join(10)
    assert accepted
    assert sorted(recorded(svc, sender)) == sorted(accepted)
    assert declared_counts(svc, sender) == [len(accepted)]
    assert sender.unsent == []


def test_a_batch_that_waited_for_the_close_takes_no_line_from_it(svc: Service) -> None:
    """A line taken before the wait would be sent after the last batch and refused."""
    sender = service_sender(svc)
    send_lock = sender._sending  # type: ignore[reportPrivateUsage]

    class CloseGetsTheLockFirst:
        def __enter__(self) -> None:
            sender._sending = send_lock  # type: ignore[reportPrivateUsage]
            sender.close()
            svc.server.close_run(sender.run)
            send_lock.acquire()

        def __exit__(self, *args: object) -> None:
            send_lock.release()

    sender.put(line(sender, 1))
    sender._sending = CloseGetsTheLockFirst()  # type: ignore[reportPrivateUsage,assignment]
    sender.send_some()
    assert recorded(svc, sender) == [1]
    assert declared_counts(svc, sender) == [1]


@pytest.mark.parametrize("make_sender", [service_sender, script_sender])
def test_close_ends_and_loses_no_line_while_new_lines_keep_coming(
    svc: Service, monkeypatch: pytest.MonkeyPatch, make_sender: Callable[[Service], Sender]
) -> None:
    sender = make_sender(svc)
    request = svc.client.request
    accepted: list[int] = []
    batches: list[str] = []

    def put_lines(count: int) -> None:
        for _ in range(count):
            number = len(accepted) + 1
            if sender.put(line(sender, number)):
                accepted.append(number)

    def request_while_lines_come(*args: Any) -> Any:
        batches.append("sent")
        if len(batches) < 10:  # lets a close that waits for an empty queue end and fail
            put_lines(BATCH_LINES + 1)
        return request(*args)

    put_lines(BATCH_LINES)
    monkeypatch.setattr(svc.client, "request", request_while_lines_come)
    sender.close()
    assert batches == ["sent", "sent"]
    assert recorded(svc, sender) == accepted
    assert declared_counts(svc, sender) == [len(accepted)]


def test_the_run_is_marked_ended_only_after_its_last_lines_are_stored(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner reads the record as soon as the run is marked ended."""
    sender = service_sender(svc)
    run = svc.server.runs[sender.run]
    add = svc.store.add
    marked_before_stored: list[bool] = []

    def add_and_look(name: str, lines: list[dict[str, object]]) -> int:
        marked_before_stored.append(bool(run.made) or run.ended.is_set())
        return add(name, lines)

    monkeypatch.setattr(svc.store, "add", add_and_look)
    sender.put(line(sender, 1))
    sender.close()
    assert marked_before_stored == [False]
    assert run.made
    assert run.ended.is_set()


def test_a_full_batch_is_sent_without_waiting(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Waiting with a full batch would make a fast agent fill the queue and lose lines."""
    monkeypatch.setattr(client, "BATCH_S", 10)
    sender = script_sender(svc)
    for number in range(1, BATCH_LINES + 1):
        sender.put(line(sender, number))
    began = time.monotonic()
    sender._send_batch(block=True)  # type: ignore[reportPrivateUsage]
    assert time.monotonic() - began < 10
    assert len(svc.store.lines(sender.run)) == BATCH_LINES


def test_a_part_batch_waits_for_more_lines(svc: Service) -> None:
    sender = script_sender(svc)
    sender.put(line(sender, 1))
    began = time.monotonic()
    sender._send_batch(block=True)  # type: ignore[reportPrivateUsage]
    assert time.monotonic() - began >= BATCH_S * 0.9
    assert len(svc.store.lines(sender.run)) == 1


def test_a_notice_is_in_the_record_or_on_stderr_but_never_both(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    sender = service_sender(svc)
    run = run_of(svc, sender)
    svc.process.register(run)
    observer = ungated.Observer(svc.process)

    call_inside(run, svc.process.notice, "newer_version", "httpx", "httpx 9.0 is new")
    sender.close()
    assert capsys.readouterr().err == ""
    assert svc.process.report == []

    call_inside(run, svc.process.notice, "newer_version", "openai", "openai 9.0 is new")
    for _ in range(3):
        call_inside(run, observer.observe, "requests", "api.acme.com", "POST")
    errors = capsys.readouterr().err
    assert errors.count(f"scrimmage: openai 9.0 is new (in run {run.name})") == 1
    assert errors.count("requests sent a POST request to api.acme.com around the gate") == 1
    assert [x["notice"] for x in svc.process.report] == ["newer_version", "ungated"]

    messages = [x["message"] for x in svc.closed(run.name) if "notice" in x]
    assert messages == ["httpx 9.0 is new"]


def test_a_call_that_finishes_after_the_last_batch_is_on_stderr_once(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    sender = service_sender(svc)
    run = run_of(svc, sender)
    calls = [run.begin("get_order", {}), run.begin("get_order", {}), run.begin("other", {})]
    sender.close()
    for call in calls:
        run.finish(call, result="late")
    errors = capsys.readouterr().err
    assert errors.count("a call to tool:get_order (refused) finished after") == 1
    assert errors.count("a call to tool:other (refused) finished after") == 1
    assert not [x for x in svc.closed(run.name) if "call" in x]


@pytest.mark.parametrize("sent_a_line_before", [True, False])
def test_a_child_process_that_outlives_its_run_reports_on_stderr(
    svc: Service, capsys: pytest.CaptureFixture[str], sent_a_line_before: bool
) -> None:
    svc.server.open_run("run-child", "baseline", {}, service=False)
    sender = Sender(svc.client, "run-child", PROC, eager=True)
    run = run_of(svc, sender)
    if sent_a_line_before:
        run.notice("newer_version", "httpx", "httpx 9.0 is new")
    svc.server.close_run("run-child")

    run.notice("structure", "scrimmage", "a gate cannot work")
    for _ in range(2):
        run.finish(run.begin("get_order", {}), result="x")
    errors = capsys.readouterr().err
    assert errors.count("a gate cannot work (in run run-child)") == 1
    assert errors.count("a call to tool:get_order (refused) finished after") == 1
    assert "httpx 9.0" not in errors
    assert "a process joined the run" not in errors
    assert sender.unsent == []


def test_lines_for_a_run_that_never_existed_are_dropped_and_counted(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    sender = Sender(svc.client, "run-never", PROC, eager=True)
    run_of(svc, sender)
    for number in range(3):
        assert sender.put(line(sender, number)) is True
    assert sender.unsent == []
    assert sender.dropped == 3
    assert capsys.readouterr().err == ""


def test_a_saved_file_refused_after_the_run_closed_is_not_sent_again(svc: Service) -> None:
    sender = script_sender(svc)
    data = b"x" * 10
    assert sender.put_blob(hashlib.sha256(data).hexdigest(), data) is True
    svc.server.close_run(sender.run)
    sender.flush()
    assert sender.unsent_posts == []


def test_a_long_lived_service_reports_every_late_call_and_keeps_its_startup_report_small(
    svc: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runner refuses a startup report that is too long."""
    process = svc.process
    run_count = LATE_TOLD_MAX + 500
    for i in range(run_count):
        process.unattached("ungated", "requests", "requests sent a GET request", run=f"run-{i}")
        process.late_call(f"run-{i}", "tool:get_order", "real")
    assert capsys.readouterr().err.count("finished after its record closed") == run_count
    assert len(process.late_told) == LATE_TOLD_MAX

    # The newest call is still remembered. The oldest was forgotten, so it is told again.
    process.late_call(f"run-{run_count - 1}", "tool:get_order", "real")
    assert capsys.readouterr().err == ""
    process.late_call("run-0", "tool:get_order", "real")
    assert "(in run run-0)" in capsys.readouterr().err

    for i in range(300):
        process.unattached("structure", "scrimmage", f"a distinct mistake {i}")
    *notices, more = process.notices()
    assert len(notices) == REPORT_MAX
    assert [x["notice"] for x in notices].count("ungated") == 1
    assert more["message"] == f"{302 - REPORT_MAX} more notices were left out"
    assert len(json.dumps(process.notices())) < 20_000


def test_a_closed_stderr_does_not_raise_in_the_agents_call(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed_stderr = io.StringIO()
    closed_stderr.close()
    monkeypatch.setattr(sys, "stderr", closed_stderr)
    svc.process.unattached("structure", "scrimmage", "a gate cannot work")
    assert [x["notice"] for x in svc.process.report] == ["structure"]
