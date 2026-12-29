"""Tests of scrimmage test called from Python code that has its own signals and threads.

No agent starts here. Most tests replace the runner's `one`, the function that does a run.
"""

import asyncio
import contextlib
import json
import os
import signal
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from conftest import Project
from scrimmage import cli, entry
from scrimmage.runner import Runner
from test_cli_json import messages

# This fixture fails a test that leaves another SIGINT or SIGTERM handler behind.
pytestmark = pytest.mark.usefixtures("signals_kept")

WAIT_S = 30  # only a broken product waits this long
STOPPED = ["stopped by SIGTERM; every run was stopped"]


def replace_runs(monkeypatch: pytest.MonkeyPatch, signals: list[signal.Signals]) -> None:
    """Make every run do nothing, except that the first one sends these signals."""
    unsent = list(signals)

    def one(self: Runner, row: object) -> None:
        while unsent:
            os.kill(os.getpid(), unsent.pop(0))

    monkeypatch.setattr(Runner, "one", one)


def run_test(project: Project) -> tuple[int, dict[str, Any]]:
    """Run scrimmage test --json and return its exit code and its report."""
    exit_code = cli.main(["test", "--json", str(project.toml)])
    return exit_code, json.loads(project.capsys.readouterr().out)


def open_files() -> set[str]:
    return set(os.listdir("/proc/self/fd"))


@pytest.mark.parametrize(
    ("signals", "stop_messages"),
    [([signal.SIGUSR1], []), ([signal.SIGTERM, signal.SIGUSR1], STOPPED)],
    ids=["during a run", "after a stop signal"],
)
def test_the_callers_own_signal_handler_still_runs_once(
    signals: list[signal.Signals],
    stop_messages: list[str],
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replace_runs(monkeypatch, signals)
    received: list[signal.Signals] = []

    async def caller() -> tuple[int, dict[str, Any]]:
        handler_ran = asyncio.Event()

        def handler() -> None:
            received.append(signal.SIGUSR1)
            handler_ran.set()

        asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, handler)
        result = run_test(project)
        await asyncio.wait_for(handler_ran.wait(), WAIT_S)
        await asyncio.sleep(0)  # a wrong second call of the handler would happen here
        return result

    exit_code, report = asyncio.run(caller())
    assert received == [signal.SIGUSR1]
    assert exit_code == report["exit"]
    assert (exit_code == 3) == bool(stop_messages)
    assert messages(report, "infra") == stop_messages


def test_a_stop_signal_is_reported_once_when_the_watcher_thread_is_late(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a busy machine the watcher can read the signal after the runner has handled it."""
    runner_handled_it = threading.Event()
    watch = Runner._watch  # pyright: ignore[reportPrivateUsage]
    catch_signals = Runner.catch_signals

    def late_watch(self: Runner, wake_read: int, forward: int) -> None:
        runner_handled_it.wait(WAIT_S)
        watch(self, wake_read, forward)

    def catch_signals_and_tell(self: Runner) -> Callable[[], None]:
        release = catch_signals(self)

        def tell_and_release() -> None:
            runner_handled_it.set()
            release()

        return tell_and_release

    monkeypatch.setattr(Runner, "_watch", late_watch)
    monkeypatch.setattr(Runner, "catch_signals", catch_signals_and_tell)
    replace_runs(monkeypatch, [signal.SIGTERM])
    exit_code, report = run_test(project)
    assert exit_code == 3
    assert messages(report, "infra") == STOPPED


def test_the_run_goes_on_when_the_callers_wakeup_pipe_is_full(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Python writes a byte to the wakeup pipe for each signal. Scrimmage passes it on."""
    replace_runs(monkeypatch, [signal.SIGUSR1])
    received: list[int] = []
    old_handler = signal.signal(signal.SIGUSR1, lambda number, frame: received.append(number))
    read_end, write_end = os.pipe()
    os.set_blocking(write_end, False)
    with contextlib.suppress(BlockingIOError):  # raised once the pipe is full
        while True:
            os.write(write_end, b"\x00" * 4096)
    old_wakeup = signal.set_wakeup_fd(write_end, warn_on_full_buffer=False)
    try:
        exit_code, report = run_test(project)
    finally:
        signal.set_wakeup_fd(old_wakeup)
        signal.signal(signal.SIGUSR1, old_handler)
        os.close(read_end)
        os.close(write_end)
    assert received == [signal.SIGUSR1]
    assert exit_code == report["exit"] != 3


def test_a_run_from_a_worker_thread_works_and_leaves_nothing_open(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    replace_runs(monkeypatch, [])
    files, threads = open_files(), threading.enumerate()
    with ThreadPoolExecutor() as pool:
        exit_code, report = pool.submit(run_test, project).result()
    assert report["command"] == "test"
    assert exit_code == report["exit"] != 3
    assert open_files() == files
    assert threading.enumerate() == threads


def test_a_failed_signal_setup_is_exit_3_and_leaves_nothing_open(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    replace_runs(monkeypatch, [])

    def fail(*args: object, **options: object) -> None:
        raise ValueError("the caller replaced signal.set_wakeup_fd")

    files, threads = open_files(), threading.enumerate()
    monkeypatch.setattr(signal, "set_wakeup_fd", fail)
    # With --json another part of Scrimmage also puts the handlers back, so this runs without it.
    assert cli.main(["test", str(project.toml)]) == 3
    assert "the caller replaced signal.set_wakeup_fd" in project.capsys.readouterr().err
    assert open_files() == files
    assert threading.enumerate() == threads


def test_a_signal_just_before_the_runs_lets_no_agent_start(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watcher thread does nothing here, so the runner must stop the runs itself."""
    catch_signals = Runner.catch_signals

    def signal_then_catch(self: Runner) -> Callable[[], None]:
        entry.pending.append("SIGTERM")
        return catch_signals(self)

    monkeypatch.setattr(Runner, "_watch", lambda self, wake_read, forward: None)
    monkeypatch.setattr(Runner, "catch_signals", signal_then_catch)
    exit_code, report = run_test(project)
    assert exit_code == 3
    assert messages(report, "infra") == STOPPED
    assert report["rows"] == []
    assert not list(project.root.rglob("*.log"))  # every agent that starts gets a log
