"""Tests that stopping the runner also stops the runs it started."""

import os
import signal
import subprocess
import sys
import time

import pytest

from conftest import Project
from scrimmage import config, runner
from scrimmage.runner import Runner

pytestmark = pytest.mark.slow

GRACE_S = 1.0  # how long a run gets to end after SIGTERM, before SIGKILL
MAX_WAIT_S = 120

# Stands in for the runner. The run it starts prints its process id and ignores SIGTERM.
SMALL_RUNNER = """
import os, subprocess, sys
run = "trap '' TERM; echo $$; while :; do sleep 1; done"
subprocess.run(
    [sys.executable, "-m", "scrimmage.run_command", "sh", "-c", run],
    env={**os.environ, "SCRIMMAGE_RUNNER_PID": str(os.getpid())},
    start_new_session=True,
)
"""


def test_cancel_stops_every_run_in_one_grace_period_not_one_each(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "KILL_GRACE_S", GRACE_S)
    test_runner = Runner(config.load(project.toml))
    ignore_sigterm = "trap '' TERM; echo ready; read line"
    runs = [
        subprocess.Popen(
            ["sh", "-c", ignore_sigterm],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=True,
        )
        for _ in range(4)
    ]
    try:
        for number, run in enumerate(runs):
            assert run.stdout is not None
            assert run.stdout.readline() == b"ready\n"
            test_runner.procs[f"run-{number}"] = run
        started = time.monotonic()
        test_runner.cancel()
        seconds = time.monotonic() - started
        assert [run.returncode for run in runs] == [-signal.SIGKILL] * 4
        assert GRACE_S <= seconds < 2 * GRACE_S
    finally:
        for run in runs:
            run.communicate()  # closes its input, which ends a run that was not stopped
        test_runner.server.server.server_close()


def test_a_run_ends_when_its_runner_is_killed() -> None:
    small_runner = subprocess.Popen([sys.executable, "-c", SMALL_RUNNER], stdout=subprocess.PIPE)
    assert small_runner.stdout is not None
    run_pid = int(small_runner.stdout.readline())
    small_runner.kill()  # SIGKILL, so the runner cannot stop its run itself
    try:
        # The run shares this output, so the output ends only when the run has ended.
        small_runner.communicate(timeout=MAX_WAIT_S)
    except subprocess.TimeoutExpired:
        os.kill(run_pid, signal.SIGKILL)
        raise
