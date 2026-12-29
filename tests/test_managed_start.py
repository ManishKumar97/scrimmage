"""Tests of a web service that Scrimmage starts itself, with the start setting.

Each test runs the real command against a real copy of the example service.
"""

import contextlib
import http.server
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import FrameType
from typing import Any

import pytest

from conftest import ACME, EXAMPLE
from fakes.openai_server import FakeOpenAI
from scrimmage import managed, runner
from scrimmage.cli import main
from scrimmage.managed import Managed

pytestmark = pytest.mark.slow

EVENT_S = 300.0  # the longest wait for something that must happen, on a very busy machine
TEST_LIMIT_S = 900
LONG_WAIT = f"ready_timeout = {EVENT_S:g}"
SHOP_KEY = "shop-key-5a1d9c0e7b"
SCRIMMAGE = Path(sys.executable).parent / "scrimmage"
UVICORN = f"{sys.executable} -m uvicorn"
SERVE = f"{UVICORN} acme.service:app --port {{port}} --loop asyncio"
# By default uvicorn restarts a worker that is silent for 5 s, as one on a busy machine can be.
TWO_WORKERS = "--workers 2 --timeout-worker-healthcheck 300"
TOOLS = [
    "acme.tools:get_order",
    "acme.tools:check_inventory",
    "acme.tools:refund_order",
    "acme.tools:get_stock",
]
FILE = """[agent]
start   = 'START'
service = "http://127.0.0.1:{port}/chat"
body    = {message = "{question}", session = "{session}"}
answer  = "reply"
tools   = TOOL_LIST
real    = ["tool:check_inventory", "process:uname"]
model_hosts = [{host = "127.0.0.1", provider = "openai"}]
runs = RUNS
record_grace_s = 0.2
record_wait_s = 10
EXTRA
[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]

[[test.mock]]
call    = "tool:get_order"
returns = "shipped, Oct 30"

[[test.mock]]
call    = "tool:get_stock"
returns = {sku = "SKU-42", count = 12}
"""
# Programs written beside the example service. Each one misbehaves in its own way.
PROGRAMS = {
    "broken.py": 'raise RuntimeError("the shop database is down")\n',
    "sleepy.py": "import time\n\ntime.sleep(600)\n",
    "slow.py": "import time\n\ntime.sleep(3)\nfrom acme.service import app\n",
    "prints_key.py": """import os

print("the shop key is", os.environ["SHOP_KEY"], flush=True)
raise SystemExit(1)
""",
    # Its workers note SIGTERM in a file and keep running.
    "ignores_sigterm.py": """import signal
from pathlib import Path

from acme.service import app as shop


async def app(scope, receive, send):
    if scope["type"] == "lifespan":  # uvicorn has set its own handlers by now
        signal.signal(signal.SIGTERM, lambda *_: Path("stop-began").touch())
    await shop(scope, receive, send)
""",
    "says_in_use.py": """import sys

port = sys.argv[1]
print(f"DEBUG: port {port} not in use by a previous run, continuing")
print(f"INFO: config listen_port={port}; session store in use: redis")
raise SystemExit(1)
""",
    # Ends the way uvicorn does when it cannot take its port.
    "bind_error.py": """import sys

port, wording = sys.argv[1], sys.argv[2]
if wording == "ipv6":
    print(f"ERROR: [Errno 98] error while attempting to bind on address ('::1', {port}, 0, 0):"
        " address already in use")
else:
    print("2026-11-22 18:37:33,068 config.py:605 uvicorn.error:605 ERROR [Errno 98]"
        " Address already in use")
raise SystemExit(3)
""",
    "crashes_with_client.py": """import socket
import sys

server = socket.create_server(("127.0.0.1", int(sys.argv[1])))
clients = []
while True:
    client, _ = server.accept()
    clients.append(client)
    if client.recv(4) == b"hold":
        raise RuntimeError("the shop crashed while it held a client")
""",
    # Leaves a daemon that holds the port, outside the process group of the copy.
    "daemon.py": """import os
import socket
import sys
import time

server = socket.create_server(("127.0.0.1", int(sys.argv[1])))
if os.fork() == 0:
    os.setsid()
    with open("daemons.txt", "a") as pids:
        print(os.getpid(), file=pids)
    time.sleep(120)
else:
    while not os.path.exists("daemons.txt"):
        time.sleep(0.02)
""",
}
GROUPS: list[int] = []  # the process group of every copy the test started


def group(pgid: int) -> list[int]:
    """The processes of a group that still run."""
    found: list[int] = []
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except OSError:
            continue  # it ended while it was read
        state, process_group = fields[0], int(fields[2])
        if process_group == pgid and state not in ("Z", "X"):  # Z and X have ended
            found.append(int(entry.name))
    return found


def kill_copies() -> None:
    """End what a failed test left running."""
    for pgid in GROUPS:
        if group(pgid):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(pgid, signal.SIGKILL)


def over_time(signum: int, frame: FrameType | None) -> None:
    del signum, frame
    kill_copies()
    raise TimeoutError(f"the test ran past {TEST_LIMIT_S} s")


@pytest.fixture(autouse=True)
def time_limit() -> Iterator[None]:
    previous = signal.signal(signal.SIGALRM, over_time)
    signal.alarm(TEST_LIMIT_S)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
        GROUPS.clear()


def wait_until(check: Callable[[], object], within: float = EVENT_S) -> None:
    deadline = time.monotonic() + within
    while not check():
        if time.monotonic() > deadline:
            raise TimeoutError("it did not happen in time")
        time.sleep(0.02)


def environ(pid: int) -> dict[str, str]:
    items = Path(f"/proc/{pid}/environ").read_bytes().decode().split("\0")
    return dict(item.split("=", 1) for item in items if "=" in item)


class Shop:
    """The example service in its own folder, a fake model, and every copy started."""

    def __init__(
        self, folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self.root = folder
        shutil.copytree(EXAMPLE, folder, ignore=shutil.ignore_patterns("__pycache__"))
        for name, text in PROGRAMS.items():
            (folder / name).write_text(text)
        for name in list(os.environ):
            if name.startswith("SCRIMMAGE_"):
                monkeypatch.delenv(name)
        self.fake = FakeOpenAI(ACME)
        self.fake.start()
        monkeypatch.setenv("OPENAI_BASE_URL", self.fake.base_url)
        monkeypatch.setenv("OPENAI_API_KEY", "test")
        self.monkeypatch, self.capsys = monkeypatch, capsys
        self.copies: list[Managed] = []
        self.spawned: list[Spawned] = []
        self.at_stop: list[Callable[[Managed], None]] = []  # called just before a copy is stopped
        launch, stop = Managed.launch, Managed.stop

        def noted_launch(copy: Managed, log: int) -> None:
            launch(copy, log)
            assert copy.proc is not None
            GROUPS.append(copy.proc.pid)
            if copy not in self.copies:
                self.copies.append(copy)

        def watched_stop(copy: Managed) -> None:
            try:
                for check in self.at_stop:
                    check(copy)
            finally:
                stop(copy)

        monkeypatch.setattr(Managed, "launch", noted_launch)
        monkeypatch.setattr(Managed, "stop", watched_stop)

    def write(self, start: str, *, runs: int = 1, extra: str = LONG_WAIT) -> Path:
        text = FILE.replace("START", start).replace("TOOL_LIST", json.dumps(TOOLS))
        path = self.root / "scrimmage.toml"
        path.write_text(text.replace("RUNS", str(runs)).replace("EXTRA", extra))
        return path

    def run(self, *args: str) -> tuple[int, str]:
        self.capsys.readouterr()
        code = main(list(args))
        output = self.capsys.readouterr()
        return code, output.out + output.err

    def test(self, start: str, **settings: Any) -> tuple[int, str]:
        return self.run("test", str(self.write(start, **settings)))

    def spawn(self, *args: str) -> "Spawned":
        """Run the scrimmage command in its own process, so that a test can send it a signal."""
        output = self.root / "out.txt"
        with output.open("w") as out:
            proc = subprocess.Popen([SCRIMMAGE, *args], cwd=self.root, stdout=out, stderr=out)
        self.spawned.append(Spawned(proc, output))
        return self.spawned[-1]

    def log(self) -> Path:
        return next((self.root / "scrimmage-runs").glob("*/service.log"))

    def close(self) -> None:
        for spawned in self.spawned:
            spawned.close()
        kill_copies()
        for copy in self.copies:
            if copy.proc is not None:
                copy.proc.wait()
        self.fake.stop()


class Spawned:
    """A scrimmage command in its own process, and the copy of the service it started."""

    def __init__(self, proc: subprocess.Popen[bytes], out: Path) -> None:
        self.proc, self.out = proc, out
        self.copy = 0  # the process id of the copy, which is also its process group
        self.token_folder: Path | None = None

    def found_copy(self) -> bool:
        """Whether the copy has started. Its environment names the token file."""
        for children in Path(f"/proc/{self.proc.pid}/task").glob("*/children"):
            with contextlib.suppress(OSError):
                for pid in map(int, children.read_text().split()):
                    token_file = environ(pid).get("SCRIMMAGE_TOKEN_FILE")
                    if token_file:
                        self.copy, self.token_folder = pid, Path(token_file).parent
                        GROUPS.append(pid)
                        return True
        return False

    def text(self) -> str:
        return self.out.read_text()

    def close(self) -> None:
        if self.proc.poll() is None:
            self.found_copy()  # so that its group is ended too
            self.proc.kill()
            self.proc.wait()
        if self.token_folder is not None:
            shutil.rmtree(self.token_folder, ignore_errors=True)


@pytest.fixture
def shop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Iterator[Shop]:
    made = Shop(tmp_path / "shop", monkeypatch, capsys)
    try:
        yield made
    finally:
        made.close()


class NotFound(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.send_error(404)

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


@contextlib.contextmanager
def held_port() -> Iterator[int]:
    """A port that another server holds. It answers every request with 404."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), NotFound)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()


def no_proc(shop: Shop) -> None:
    """Act as macOS does, where nothing says which process holds a port."""
    shop.monkeypatch.setattr(managed, "sockets_on", lambda port, listen_only=False: None)


def test_a_start_script_and_all_its_processes_stop_with_the_test(shop: Shop) -> None:
    (shop.root / "serve.sh").write_text(
        f"{UVICORN} acme.service:app --port $1 --loop asyncio {TWO_WORKERS} &\nwait\n"
    )
    running: list[int] = []

    def note_processes(copy: Managed) -> None:
        wait_until(lambda: copy.log.read_text().count("scrimmage: active in service mode") == 2)
        running.extend(group(GROUPS[0]))

    shop.at_stop.append(note_processes)
    code, out = shop.test("sh serve.sh {port}", runs=2)
    assert code == 0, out
    assert "SCRIMMAGE_TOKEN_FILE" not in os.environ
    assert len(running) >= 4  # the script, uvicorn and its two workers
    assert len(GROUPS) == 1
    assert group(GROUPS[0]) == []


def test_the_child_gets_the_settings_and_no_other_scrimmage_variable(shop: Shop) -> None:
    # Left over from a service the user started by hand.
    shop.monkeypatch.setenv("SCRIMMAGE_TOKEN", "f00d" * 16)
    shop.monkeypatch.setenv("SCRIMMAGE_CHILDREN", "1")
    shop.monkeypatch.setenv("SCRIMMAGE_CONTROL_URL", "http://127.0.0.1:1")
    env: dict[str, str] = {}
    shop.at_stop.append(lambda _: env.update(environ(GROUPS[0])))
    code, out = shop.test(SERVE)
    assert code == 0, out

    copy = shop.copies[0]
    token_in_environment = any(copy.token in value for value in env.values())
    assert not token_in_environment
    assert env["OPENAI_BASE_URL"] == shop.fake.base_url
    settings = {name: value for name, value in env.items() if name.startswith("SCRIMMAGE_")}
    control_url = settings.pop("SCRIMMAGE_CONTROL_URL")
    assert control_url.startswith("http://127.0.0.1:") and control_url != "http://127.0.0.1:1"
    assert settings == {
        "SCRIMMAGE_SERVICE": "1",
        "SCRIMMAGE_MANAGED": "1",
        "SCRIMMAGE_TOOLS": ",".join(TOOLS),
        "SCRIMMAGE_ALLOW_IMPORTS": "acme.",
        "SCRIMMAGE_TOKEN_FILE": f"{copy.token_folder}/token",
        "SCRIMMAGE_ROOT_PID": str(GROUPS[0]),
    }


def test_the_token_file_is_private_and_gone_after(shop: Shop) -> None:
    modes: list[str] = []
    kept_until_stopped: list[bool] = []
    stop_groups = runner.stop_groups

    def note_modes(copy: Managed) -> None:
        assert copy.token_folder is not None
        for path in (copy.token_folder, copy.token_folder / "token"):
            modes.append(stat.filemode(path.stat().st_mode))

    def watched_stop_groups(procs: Any) -> None:
        stop_groups(procs)
        copy = shop.copies[0]
        if copy.proc in procs and copy.token_folder is not None:
            kept_until_stopped.append((copy.token_folder / "token").is_file())

    shop.at_stop.append(note_modes)
    shop.monkeypatch.setattr(runner, "stop_groups", watched_stop_groups)
    code, out = shop.test(SERVE)
    assert code == 0, out
    assert modes == ["drwx------", "-rw-------"]
    # A worker that uvicorn restarts reads the file again, so it must outlive the copy.
    assert kept_until_stopped == [True]
    copy = shop.copies[0]
    assert copy.token_folder is not None and not copy.token_folder.exists()
    records = [path for path in (shop.root / "scrimmage-runs").rglob("*") if path.is_file()]
    assert records
    token_in_records = any(copy.token.encode() in path.read_bytes() for path in records)
    assert not token_in_records


def test_service_log_holds_the_output_as_printed_and_the_error_message_hides_values(
    shop: Shop,
) -> None:
    shop.monkeypatch.setenv("SHOP_KEY", SHOP_KEY)
    code, out = shop.test(
        f"{UVICORN} prints_key:app --port {{port}}",
        extra='headers = {"x-shop-key" = "${SHOP_KEY}"}',
    )
    assert code == 3
    log = shop.log()
    assert stat.filemode(log.stat().st_mode) == "-rw-------"
    assert f"the shop key is {SHOP_KEY}" in log.read_text()
    assert "the shop key is" in out  # the message shows the last lines of the log
    key_in_message = SHOP_KEY in out
    assert not key_in_message


def test_a_child_that_exits_before_ready_is_exit_3_with_its_last_lines(shop: Shop) -> None:
    began = time.monotonic()
    code, out = shop.test(f"{UVICORN} broken:app --port {{port}}", extra="ready_timeout = 120")
    seconds = time.monotonic() - began
    assert code == 3, out
    assert "the service started with [agent] start exited with code 1 before it was ready" in out
    assert "RuntimeError: the shop database is down" in out
    assert f"its whole output is in {shop.log()}" in out
    assert "was taken before" not in out
    assert len(GROUPS) == 1  # started once
    assert seconds < 60  # it does not wait out the ready_timeout


def test_ready_timeout_sets_how_long_a_slow_service_may_take(shop: Shop) -> None:
    shop.monkeypatch.setattr(runner, "READY_S", 1.0)
    slow = f"{UVICORN} slow:app --port {{port}} --loop asyncio"
    code, out = shop.test(slow, extra="")  # the default wait, too short for this service
    assert code == 3, out
    assert "the service started with [agent] start did not answer a probe in 1 s" in out
    assert group(GROUPS[0]) == []
    folder = shop.copies[0].token_folder
    assert folder is not None and not folder.exists()

    code, out = shop.test(slow, extra=LONG_WAIT)
    assert code == 0, out


def test_check_service_starts_and_stops_the_copy(shop: Shop) -> None:
    code, out = shop.run("check", str(shop.write(SERVE)), "--service")
    assert code == 0, out
    copy = shop.copies[0]
    assert f"the service starts with: {SERVE}" in out
    assert "start the service with these two set" not in out
    assert f"POST http://127.0.0.1:{copy.port}/chat   gated" in out
    assert "(match the file)" in out
    assert "reached, no TLS, on this machine" in out
    assert group(GROUPS[0]) == []
    assert copy.token_folder is not None and not copy.token_folder.exists()
    assert not (shop.root / "scrimmage-runs").exists()

    broken = shop.write(f"{UVICORN} broken:app --port {{port}}")
    code, out = shop.run("check", str(broken), "--service")
    assert code == 3, out
    assert "RuntimeError: the shop database is down" in out
    assert "whole output" not in out  # check keeps no log, so it must not name one


@pytest.mark.parametrize(
    ("command", "stop_signal"),
    [
        (["test"], signal.SIGINT),
        (["check", "--service"], signal.SIGINT),
        (["check", "--service"], signal.SIGTERM),
    ],
)
def test_a_signal_before_the_copy_is_ready_stops_it(
    shop: Shop, command: list[str], stop_signal: signal.Signals
) -> None:
    path = shop.write(f"{UVICORN} sleepy:app --port {{port}} {TWO_WORKERS}")
    spawned = shop.spawn(*command, str(path))
    wait_until(spawned.found_copy)
    wait_until(lambda: len(group(spawned.copy)) >= 3)  # uvicorn and its two workers
    wait_until(lambda: "scrimmage: waiting for" in spawned.text())
    spawned.proc.send_signal(stop_signal)
    code = spawned.proc.wait(30)
    out = spawned.text()
    assert code == 3, out
    assert f"scrimmage: stopped by {stop_signal.name}" in out
    assert "Traceback" not in out
    assert group(spawned.copy) == []
    assert spawned.token_folder is not None and not spawned.token_folder.exists()


def test_a_ctrl_c_while_the_copy_stops_still_kills_its_workers(shop: Shop) -> None:
    """The workers ignore SIGTERM, so only the SIGKILL after the grace period ends them."""
    path = shop.write(f"{UVICORN} ignores_sigterm:app --port {{port}} --loop asyncio {TWO_WORKERS}")
    spawned = shop.spawn("test", str(path))
    wait_until(spawned.found_copy)
    stop_began = shop.root / "stop-began"
    wait_until(stop_began.exists)
    spawned.proc.send_signal(signal.SIGINT)
    code = spawned.proc.wait(30)
    seconds = time.time() - stop_began.stat().st_mtime
    out = spawned.text()
    assert code == 3, out
    assert group(spawned.copy) == []
    assert spawned.token_folder is not None and not spawned.token_folder.exists()
    # The Ctrl-C does not cut the grace period short. A worker notes its start a moment late.
    assert runner.KILL_GRACE_S - 1 < seconds < runner.KILL_GRACE_S + 5
    assert "scrimmage: stopped by SIGINT after every run had ended" in out
    assert "Traceback" not in out
    result_file = next((shop.root / "scrimmage-runs").glob("*/result.json"))
    result = json.loads(result_file.read_text())
    assert result["stopped_by"] == "interrupted"
    assert result["rows"]


def test_a_port_taken_before_the_bind_starts_the_copy_again_on_another(shop: Shop) -> None:
    # Each start leaves a child behind, which must be stopped too.
    (shop.root / "serve.sh").write_text(
        f"sleep 600 &\nexec {UVICORN} acme.service:app --port $1 --loop asyncio\n"
    )
    with held_port() as taken:
        ports = iter([taken, managed.free_port()])
        shop.monkeypatch.setattr(runner, "free_port", lambda: next(ports))
        code, out = shop.test("sh serve.sh {port}")
    assert code == 0, out
    port = shop.copies[0].port
    assert port != taken
    assert (
        f"scrimmage: port {taken} was taken before the service bound it; "
        f"started it again on port {port}, start 2 of {managed.START_TRIES}"
    ) in out
    log = shop.log().read_text()  # holds the output of both starts
    assert f"('127.0.0.1', {taken}): " in log
    assert f"Uvicorn running on http://127.0.0.1:{port}" in log
    assert [group(pgid) for pgid in GROUPS] == [[], []]


@pytest.mark.parametrize(("wording", "proc"), [("ipv6", False), ("no-address", True)])
def test_a_port_that_is_always_taken_is_exit_3_after_the_last_start(
    shop: Shop, wording: str, proc: bool
) -> None:
    """Without an address in the bind error, /proc says that another process holds the port."""
    if not proc:
        no_proc(shop)
    with held_port() as taken:
        shop.monkeypatch.setattr(runner, "free_port", lambda: taken)
        code, out = shop.test(f"{sys.executable} bind_error.py {{port}} {wording}")
    assert code == 3, out
    tries = managed.START_TRIES
    ports = ", ".join([str(taken)] * tries)
    assert f"exited with code 3 before it was ready, after {tries} starts on ports {ports}" in out
    assert out.count(f"port {taken} was taken before the service bound it") == tries - 1
    assert "address already in use" in out.lower()
    assert "does not reach Scrimmage" not in out  # the 404 came from the other server
    assert len(GROUPS) == tries


@pytest.mark.parametrize("proc", [True, False], ids=["proc", "no-proc"])
def test_a_line_that_says_in_use_with_the_port_is_not_started_again(shop: Shop, proc: bool) -> None:
    if not proc:
        no_proc(shop)
    code, out = shop.test(f"{sys.executable} says_in_use.py {{port}}")
    assert code == 3, out
    assert "exited with code 1 before it was ready" in out
    assert "was taken before" not in out
    assert len(GROUPS) == 1


def test_a_port_held_by_another_is_not_blamed_for_a_bind_that_failed_elsewhere(
    shop: Shop,
) -> None:
    with held_port() as picked, held_port() as fixed:
        shop.monkeypatch.setattr(runner, "free_port", lambda: picked)
        code, out = shop.test(
            f"{UVICORN} acme.service:app --port {fixed} --root-path /{{port}} --loop asyncio"
        )
    assert code == 3, out
    assert f"('127.0.0.1', {fixed}): " in out
    assert "address already in use" in out
    assert "was taken before" not in out
    assert len(GROUPS) == 1


def test_a_dead_copys_own_connection_is_not_another_process_on_its_port(shop: Shop) -> None:
    """The kernel keeps the connection of a crashed copy open while its client stays."""
    port = managed.free_port()
    shop.monkeypatch.setattr(runner, "free_port", lambda: port)
    with socket.socket() as client:

        def hold_a_connection() -> None:
            while client.connect_ex(("127.0.0.1", port)) != 0:
                time.sleep(0.02)
            client.sendall(b"hold")

        threading.Thread(target=hold_a_connection, daemon=True).start()
        code, out = shop.test(f"{sys.executable} crashes_with_client.py {{port}}")
    assert code == 3, out
    assert "RuntimeError: the shop crashed while it held a client" in out
    assert "was taken before" not in out
    assert len(GROUPS) == 1


def test_a_start_that_forks_a_daemon_and_exits_0_is_not_started_again(shop: Shop) -> None:
    pids = shop.root / "daemons.txt"
    try:
        code, out = shop.test(f"{sys.executable} daemon.py {{port}}")
    finally:
        # Scrimmage cannot stop a daemon that left the process group, so the test does.
        for pid in pids.read_text().split() if pids.exists() else []:
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid), signal.SIGKILL)
    assert code == 3, out
    assert "exited with code 0 before it was ready" in out
    assert "was taken before" not in out
    assert len(GROUPS) == 1


def test_a_scrimmage_py_in_the_service_folder_is_not_run_by_the_copys_start(shop: Shop) -> None:
    (shop.root / "scrimmage.py").write_text('open("SIDE_EFFECT", "w").write("ran")\n')
    (shop.root / "serve.sh").write_text(
        f"{UVICORN} acme.service:app --port $1 --loop asyncio &\nwait\n"
    )
    code, out = shop.test("sh serve.sh {port}")
    assert code == 0, out
    assert not (shop.root / "SIDE_EFFECT").exists()
