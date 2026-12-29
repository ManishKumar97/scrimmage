"""Tests that a service Scrimmage starts always stops with its test, however the test ends."""

import contextlib
import itertools
import json
import signal
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scrimmage import runner
from test_managed_start import (
    EVENT_S,
    GROUPS,
    LONG_WAIT,
    SERVE,
    TWO_WORKERS,
    UVICORN,
    Shop,
    group,
    held_port,
    no_proc,
    shop,
    time_limit,
    wait_until,
)

pytestmark = pytest.mark.slow
__all__ = ["shop", "time_limit"]  # pytest finds these fixtures by name

# As it loads, this service starts a helper from a thread that then ends.
STARTS_HELPER = """import subprocess
import sys
import threading

HELPER = "import time; print('ready', flush=True); time.sleep(600)"


def start_helper():
    helper = subprocess.Popen([sys.executable, "-c", HELPER], stdout=subprocess.PIPE)
    helper.stdout.readline()  # the helper is running before this thread ends
    with open("helper.pid", "w") as out:
        out.write(str(helper.pid))


thread = threading.Thread(target=start_helper)
thread.start()
thread.join()
from acme.service import app
"""


class Holder:
    """Holds each request to /chat-held, and the worker that took it, until go is called."""

    def __init__(self, path: str) -> None:
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(path)
        self.server.listen()
        self.server.settimeout(EVENT_S)
        self.held: list[socket.socket] = []

    def take(self) -> int:
        """Wait for the next request and return the process id of its worker."""
        request, _ = self.server.accept()
        self.held.append(request)
        with request.makefile() as lines:
            return int(lines.readline())

    def go(self) -> None:
        for request in self.held:
            with contextlib.suppress(OSError):  # its worker may have ended
                request.sendall(b"g")

    def close(self) -> None:
        for request in self.held:
            request.close()
        self.server.close()


@pytest.fixture
def holder(monkeypatch: pytest.MonkeyPatch) -> Iterator[Holder]:
    # Not tmp_path, because the path of a socket is at most 107 bytes long.
    with tempfile.TemporaryDirectory() as folder:
        path = f"{folder}/hold.sock"
        monkeypatch.setenv("HOLD_SOCKET", path)
        made = Holder(path)
        try:
            yield made
        finally:
            made.close()


def write_held(shop: Shop, extra: str = LONG_WAIT) -> Path:
    """Write a test file for two workers that sends each request to /chat-held."""
    path = shop.write(f"{SERVE} {TWO_WORKERS}", extra=extra)
    path.write_text(path.read_text().replace('/chat"', '/chat-held"'))
    return path


def test_sigterm_mid_test_stops_the_child_and_removes_the_token_file(
    shop: Shop, holder: Holder
) -> None:
    spawned = shop.spawn("test", str(write_held(shop)))
    holder.take()  # the setup request
    holder.go()
    worker = holder.take()  # the first run
    wait_until(spawned.found_copy)
    assert worker in group(spawned.copy)
    spawned.proc.send_signal(signal.SIGTERM)
    code = spawned.proc.wait(30)
    out = spawned.text()
    assert code == 3, out
    assert "scrimmage: stopped by SIGTERM" in out
    assert "Traceback" not in out
    # The held worker cannot react to SIGTERM, so this also proves the SIGKILL.
    assert group(spawned.copy) == []
    assert spawned.token_folder is not None and not spawned.token_folder.exists()


def test_ctrl_c_during_the_setup_request_says_it_was_stopped(shop: Shop) -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent_model:
        silent_model.settimeout(EVENT_S)
        port = silent_model.getsockname()[1]
        shop.monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{port}/v1")
        spawned = shop.spawn("test", str(shop.write(SERVE)))
        model_call, _ = silent_model.accept()
        with model_call:
            wait_until(spawned.found_copy)
            spawned.proc.send_signal(signal.SIGINT)
            code = spawned.proc.wait(30)
    out = spawned.text()
    assert code == 3, out
    assert "scrimmage: stopped by SIGINT" in out
    assert "not served by Scrimmage" not in out
    assert group(spawned.copy) == []
    assert spawned.token_folder is not None and not spawned.token_folder.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux can tie a process to its parent")
def test_a_runner_killed_with_sigkill_takes_the_supervisor_and_its_workers(
    shop: Shop, holder: Holder
) -> None:
    spawned = shop.spawn("test", str(write_held(shop)))
    holder.take()  # the setup request
    holder.go()
    holder.take()  # the first run
    wait_until(spawned.found_copy)
    wait_until(lambda: shop.log().read_text().count("active in service mode") == 2)
    assert len(group(spawned.copy)) >= 3  # uvicorn and its two workers
    spawned.proc.kill()
    spawned.proc.wait()
    wait_until(lambda: group(spawned.copy) == [])


def test_a_child_that_dies_mid_test_stops_the_test_with_exit_3_naming_the_log(shop: Shop) -> None:
    sent: list[str] = []
    served = runner.Runner.served

    def kill_copy_before_second_run(self: runner.Runner, run: str, row: Any) -> Any:
        sent.append(run)
        if len(sent) == 2:
            copy = shop.copies[0].proc
            assert copy is not None
            copy.kill()
            copy.wait()
        return served(self, run, row)

    shop.monkeypatch.setattr(runner.Runner, "served", kill_copy_before_second_run)
    code, out = shop.test(SERVE, runs=4)
    assert code == 3, out
    assert (
        "the service started with [agent] start exited with signal SIGKILL during the test, "
        "so no further run was sent"
    ) in out
    assert f"its whole output is in {shop.log()}" in out
    assert len(sent) == 2
    folder = shop.copies[0].token_folder
    assert folder is not None and not folder.exists()


def test_workers_2_both_serve_runs_and_both_stop(shop: Shop, holder: Holder) -> None:
    path = write_held(shop, extra=f"parallel = 2\n{LONG_WAIT}")
    text = path.read_text()
    first_test = text[text.index("[[test]]") :]
    path.write_text(text + first_test.replace("order-status", "order-status-again"))
    first_is_held = threading.Event()
    turns = itertools.count()
    served = runner.Runner.served

    def send_in_turn(self: runner.Runner, run: str, row: Any) -> Any:
        # A held worker accepts nothing, so the second run reaches the other worker.
        if next(turns) == 1:
            first_is_held.wait(EVENT_S)
        return served(self, run, row)

    def hold_both_runs() -> set[int]:
        try:
            holder.take()  # the setup request
            holder.go()
            first = holder.take()
            first_is_held.set()
            return {first, holder.take()}
        finally:
            first_is_held.set()
            holder.go()

    shop.monkeypatch.setattr(runner.Runner, "served", send_in_turn)
    running: list[int] = []
    shop.at_stop.append(lambda _: running.extend(group(GROUPS[0])))
    with ThreadPoolExecutor() as pool:
        holding = pool.submit(hold_both_runs)
        code, out = shop.run("test", str(path))
        workers = holding.result()
    assert code == 0, out
    assert len(workers) == 2
    records = (shop.root / "scrimmage-runs").glob("*/run-*.jsonl")
    lines = [json.loads(line) for path in records for line in path.read_text().splitlines()]
    assert {line["summary"]["claimed_by"]["pid"] for line in lines if "summary" in line} == workers
    assert workers <= set(running)
    assert group(GROUPS[0]) == []


@pytest.mark.parametrize("proc", [True, False], ids=["proc", "no-proc"])
def test_a_port_taken_while_the_app_loads_slowly_names_the_copys_exit(
    shop: Shop, proc: bool
) -> None:
    """Another server answers the probe long before the copy finds that its port is taken."""
    if not proc:
        no_proc(shop)
    # Longer than 3 s, a wait that was once too short for a slow machine.
    (shop.root / "loads_slowly.py").write_text(
        "import time\n\ntime.sleep(4)\nfrom acme.service import app\n"
    )
    shop.monkeypatch.setattr(runner, "START_TRIES", 1)
    with held_port() as taken:
        shop.monkeypatch.setattr(runner, "free_port", lambda: taken)
        code, out = shop.test(f"{UVICORN} loads_slowly:app --port {{port}} --loop asyncio")
    assert code == 3, out
    assert "the service started with [agent] start exited with code 3 before it was ready" in out
    assert "address already in use" in out


def test_a_copy_that_answers_without_the_gate_is_named_at_once(shop: Shop) -> None:
    began = time.monotonic()
    code, out = shop.test(
        f"{sys.executable} -m http.server {{port}} --bind 127.0.0.1", extra="ready_timeout = 120"
    )
    seconds = time.monotonic() - began
    assert code == 3, out
    assert "x-scrimmage-run does not reach Scrimmage" in out
    assert seconds < 60  # it does not wait out the ready_timeout


def test_a_port_held_by_a_process_that_never_answers_ends_the_probe_when_the_copy_exits(
    shop: Shop,
) -> None:
    shop.monkeypatch.setattr(runner, "START_TRIES", 1)
    with socket.create_server(("127.0.0.1", 0)) as silent_server:
        port = silent_server.getsockname()[1]
        shop.monkeypatch.setattr(runner, "free_port", lambda: port)
        began = time.monotonic()
        code, out = shop.test(SERVE)
        seconds = time.monotonic() - began
    assert code == 3, out
    assert "the service started with [agent] start exited with code 3 before it was ready" in out
    assert "address already in use" in out
    assert seconds < 30  # how long one probe waits for a reply


def test_a_helper_started_from_a_thread_that_ends_runs_until_the_copy_stops(shop: Shop) -> None:
    """Linux can end a process when the thread that started it ends. A helper must not be."""
    (shop.root / "starts_helper.py").write_text(STARTS_HELPER)
    running: list[int] = []
    shop.at_stop.append(lambda _: running.extend(group(GROUPS[0])))
    code, out = shop.test(f"{UVICORN} starts_helper:app --port {{port}} --loop asyncio")
    assert code == 0, out
    assert int((shop.root / "helper.pid").read_text()) in running
    assert group(GROUPS[0]) == []
