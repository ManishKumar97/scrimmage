"""Tests of an agent that runs inside a web service, with real uvicorn processes."""

import http.client
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NoReturn

import jsonschema
import pytest

import fakes
from conftest import ACME, EXAMPLE, RECORD_SCHEMA
from fakes.openai_server import FakeOpenAI
from fakes.web_server import Web
from ports import free_port
from scrimmage import bootstrap, config, protocol, runner, service_client
from scrimmage.cli import main
from scrimmage.config import Mock, ModelHost
from scrimmage.control import ControlServer
from scrimmage.plan import Plan
from scrimmage.records import RecordStore
from service_harness import eventually
from test_schemas import validator

pytestmark = pytest.mark.slow

BIN = Path(sys.executable).parent
TOOLS = (
    "acme.tools:get_order,acme.tools:check_inventory,acme.tools:refund_order,acme.tools:get_stock"
)
ACTIVE = re.compile(r"scrimmage: active in service mode \(pid (\d+)\)")
READY = "Application startup complete"
JSON_TYPE = {"content-type": "application/json"}


def is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)  # signal 0 only asks whether the process exists
    except ProcessLookupError:
        return False
    return True


class Running:
    """A uvicorn process that serves the example app."""

    def __init__(self, command: list[str], root: Path, env: dict[str, str], port: int) -> None:
        self.port = port
        self.log = root.parent / f"service-{port}.log"
        with self.log.open("w") as log:
            self.proc = subprocess.Popen(
                command, cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=log
            )

    @property
    def text(self) -> str:
        """What the service has written to stderr so far."""
        return self.log.read_text()

    def workers(self) -> list[int]:
        return [int(pid) for pid in ACTIVE.findall(self.text)]

    def is_ready(self, workers: int) -> bool:
        # A single worker says its app started before it opens the port, so both lines count.
        return "Uvicorn running on" in self.text and self.text.count(READY) >= workers

    def post(
        self, path: str, body: object = None, headers: dict[str, str] | None = None
    ) -> tuple[int, Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            data = json.dumps(body or {}).encode()
            connection.request("POST", path, data, {**JSON_TYPE, **(headers or {})})
            reply = connection.getresponse()
            raw = reply.read().decode()
        finally:
            connection.close()
        try:
            return reply.status, json.loads(raw)
        except ValueError:
            return reply.status, raw

    def stop(self) -> None:
        """Stop the service and wait until all its processes are gone."""
        self.proc.terminate()
        try:
            self.proc.wait(20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        for pid in self.workers():
            eventually(lambda pid=pid: not is_running(pid))


class Services:
    """A copy of the example app, a token file, and the services a test starts."""

    def __init__(self, tmp_path: Path, control: str, token: str, **env: str) -> None:
        self.root = tmp_path / "acme-bot"
        shutil.copytree(EXAMPLE, self.root, ignore=shutil.ignore_patterns("__pycache__"))
        self.token = token
        self.token_file = tmp_path / "token"
        self.token_file.write_text(token)
        self.token_file.chmod(0o600)
        self.control = control
        self.extra_env = env
        self.services: list[Running] = []

    def env(self, bin_dir: Path = BIN, **more: str) -> dict[str, str]:
        """The environment of a service. An empty value removes the variable."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("SCRIMMAGE_")}
        env.update(
            PATH=f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
            SCRIMMAGE_SERVICE="1",
            SCRIMMAGE_TOKEN_FILE=str(self.token_file),
            SCRIMMAGE_CONTROL_URL=self.control,
            SCRIMMAGE_TOOLS=TOOLS,
            SCRIMMAGE_ALLOW_IMPORTS="acme.",
        )
        env.update(self.extra_env)
        env.update(more)
        return {k: v for k, v in env.items() if v}

    def start(
        self,
        *args: str,
        workers: int = 1,
        wait: bool = True,
        bin_dir: Path = BIN,
        app: str = "acme.service:app",
        bare: bool = False,
        **env: str,
    ) -> Running:
        """bare starts uvicorn without scrimmage-run."""
        port = free_port()
        command = [] if bare else [str(bin_dir / "scrimmage-run")]
        command += [str(bin_dir / "uvicorn"), app, "--port", str(port), "--loop", "asyncio"]
        if workers > 1:
            command += ["--workers", str(workers)]
        service = Running([*command, *args], self.root, self.env(bin_dir, **env), port)
        self.services.append(service)
        if wait:
            eventually(
                lambda: service.is_ready(workers) or service.proc.poll() is not None, within=60
            )
            if service.proc.poll() is not None:
                raise RuntimeError(f"the service did not start\n{service.text}")
        return service

    def close(self) -> None:
        for service in self.services:
            service.stop()


class Lab(Services):
    """Services with a control server of their own, for tests that send each request by hand."""

    def __init__(self, tmp_path: Path) -> None:
        token = secrets.token_hex(32)
        self.store = RecordStore(tmp_path / "records")
        self.server = ControlServer(token, self.store)
        self.server.start()
        super().__init__(tmp_path, self.server.url, token)

    def open(
        self, mocks: tuple[Mock, ...] = (), real: tuple[str, ...] = ()
    ) -> tuple[str, dict[str, str]]:
        """Open a run, and return its name and the header that its request carries."""
        name = f"run-{secrets.token_hex(6)}"
        plan = Plan(
            run=name,
            test="t",
            row="baseline",
            mocks=mocks,
            faults=(),
            tools=tuple(TOOLS.split(",")),
            real=real,
            time_limit_s=60.0,
            model_hosts=(ModelHost("127.0.0.1", "openai"),),  # the fake model server
            service=True,
        )
        self.server.open_run(name, "baseline", plan.to_json(), service=True)
        return name, {"x-scrimmage-run": f"{name}.{protocol.run_mac(self.token, name)}"}

    def lines(self, name: str) -> list[dict[str, Any]]:
        """The record of a run, once it is complete."""
        eventually(lambda: self.server.runs[name].made, within=30)
        return self.store.lines(name)

    def close(self) -> None:
        super().close()
        self.server.stop()


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[Lab]:
    made = Lab(tmp_path)
    try:
        yield made
    finally:
        made.close()


def test_a_python_child_is_refused_in_a_run_and_untouched_outside_one(lab: Lab) -> None:
    service = lab.start(workers=2)
    workers = service.workers()
    assert len(workers) == 2
    assert service.proc.pid not in workers
    assert service.post("/child") == (200, {"reply": "child ran"})

    name, headers = lab.open()
    _, reply = service.post("/child", headers=headers)
    assert "service runs refuse every process start" in reply["reply"]
    assert 'Add "process:python' in reply["reply"]
    lines = lab.lines(name)
    assert [x["by_config"] for x in lines if x.get("reason") == "service_child"] == [True]
    # The worker itself is a service process, not a child of the agent.
    assert {x["proc"]["pid"] for x in lines} <= set(workers)
    assert "process" not in [x.get("notice") for x in lines]


def test_a_web_write_in_a_run_is_refused_and_never_sent(lab: Lab) -> None:
    server = Web()
    try:
        service = lab.start()
        for path in ("/urllib-post", "/aiohttp-post"):
            name, headers = lab.open()
            _, reply = service.post(path, {"message": server.url("/w")}, headers)
            assert "ScrimmageRefused" in reply["reply"]
            refused = [x for x in lab.lines(name) if x.get("reason") == "web_write"]
            assert [(x["call"], x["action"], x["method"]) for x in refused] == [
                ("http:127.0.0.1", "refused", "POST")
            ]
        assert server.hits == []
    finally:
        server.stop()


def trackers_in(folder: Path) -> list[int]:
    """The resource trackers of multiprocessing that run in this folder."""
    found: list[int] = []
    for process in Path("/proc").glob("[0-9]*"):
        try:
            command = (process / "cmdline").read_bytes()
            if (
                b"resource_tracker import main" in command
                and (process / "cwd").readlink() == folder
            ):
                found.append(int(process.name))
        except OSError:  # the process ended or belongs to another user
            continue
    return found


@pytest.mark.parametrize("workers", [1, 2])
def test_a_service_starts_one_resource_tracker_and_the_tracker_starts_none(
    lab: Lab, workers: int
) -> None:
    lab.start(workers=workers)
    trackers = trackers_in(lab.root)
    assert len(trackers) == 1
    time.sleep(1)  # enough for the tracker to start one of its own
    assert trackers_in(lab.root) == trackers


def test_a_service_mode_python_that_never_serves_starts_no_tracker(lab: Lab) -> None:
    code = (
        "from multiprocessing import resource_tracker\n"
        "from scrimmage import state\n"
        "print(state.process() is not None, resource_tracker._resource_tracker._pid)\n"
    )
    result = subprocess.run(
        [BIN / "scrimmage-run", sys.executable, "-c", code],
        cwd=lab.root,
        env=lab.env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.stdout == "True None\n", result.stderr


TRACKER = "from multiprocessing.resource_tracker import main;main(5)"
FORKSERVER = "from multiprocessing.forkserver import main; "
HELPERS = {
    "tracker": ["-c", TRACKER],
    "options first": ["-Xdev", "-W", "a", "--check-hash-based-pycs", "always", "-c", TRACKER],
    "forkserver": ["-c", FORKSERVER + "main(3, 4, ['__main__'], **{'a': [1]})"],
    "forkserver that reads its arguments": [
        "-c",
        "import sys; " + FORKSERVER + "main(3, 4, [], sys_argv=sys.argv[1:], **{'a': 7})",
        "app.py",
    ],
    "tracker of loky": [
        "-c",
        "from joblib.externals.loky.backend.resource_tracker import main; main(5, False)",
    ],
}
LOOKALIKES = {
    "more code after": ["-c", TRACKER + "; import os"],
    "a script first": ["app.py", "-c", TRACKER],
    "a module first": ["-m", "app", "-c", TRACKER],
    "other code first": ["-cimport os", "-c", TRACKER],
    "-c is the value of -X": ["-X", "-c", TRACKER],
    "an argument after": ["-c", TRACKER, "more"],
    "a call in the arguments": ["-c", FORKSERVER + "main(__import__('os').getpid())"],
    "a call in the keywords": ["-c", FORKSERVER + "main(3, 4, [], **dict(a=print()))"],
}


@pytest.mark.parametrize("arguments", HELPERS.values(), ids=HELPERS)
def test_a_helpers_exact_command_line_keeps_scrimmage_off(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    monkeypatch.setattr(sys, "orig_argv", [sys.executable, *arguments])
    assert bootstrap.multiprocessing_helper()


@pytest.mark.parametrize("arguments", LOOKALIKES.values(), ids=LOOKALIKES)
def test_a_command_line_that_only_looks_like_a_helpers_keeps_scrimmage_on(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    monkeypatch.setattr(sys, "orig_argv", [sys.executable, *arguments])
    assert not bootstrap.multiprocessing_helper()


def test_a_token_file_path_is_popped_in_each_worker(lab: Lab) -> None:
    service = lab.start(workers=2)
    # Uvicorn does not say which worker answers, so several requests are sent.
    views = [service.post("/env")[1] for _ in range(8)]
    assert [view["token_file"] for view in views] == [False] * 8


def test_a_teams_spawn_pool_worker_started_from_a_worker_stays_off_and_runs(lab: Lab) -> None:
    service = lab.start()
    assert service.post("/spawn") == (200, {"scrimmage": False, "token_file": False})


def test_the_token_file_must_be_0600_and_owned(lab: Lab) -> None:
    lab.token_file.chmod(0o644)
    service = lab.start(wait=False)
    assert service.proc.wait(60) == 1
    assert "has mode 644; it must be 600" in service.text
    assert "the service stops before it serves a request" in service.text


def test_scrimmage_token_in_a_service_environment_stops_naming_the_file(lab: Lab) -> None:
    service = lab.start(wait=False, SCRIMMAGE_TOKEN=lab.token)
    assert service.proc.wait(60) == 1
    assert "SCRIMMAGE_TOKEN is set" in service.text
    assert "SCRIMMAGE_TOKEN_FILE" in service.text
    assert lab.token not in service.text


@pytest.mark.parametrize(
    ("arguments", "env", "message"),
    [
        (["--http", "zttp"], {}, "uvicorn --http zttp is not tested with Scrimmage"),
        ([], {"SCRIMMAGE_SERVICE": ""}, "set SCRIMMAGE_SERVICE=1"),
        ([], {"SCRIMMAGE_TOOLS": "acme.tools:no_such_tool"}, "has no function no_such_tool"),
    ],
    ids=["unknown HTTP library", "service mode is off", "missing tool"],
)
def test_a_service_that_cannot_be_gated_stops_before_it_listens(
    lab: Lab, arguments: list[str], env: dict[str, Any], message: str
) -> None:
    service = lab.start(*arguments, wait=False, **env)
    assert service.proc.wait(60) == 1
    assert message in service.text
    assert READY not in service.text


@pytest.mark.needs_python(max=(3, 11), reason="uvloop is stopped on Python 3.11 only")
def test_uvloop_on_3_11_stops_the_service_with_one_prefix(lab: Lab) -> None:
    pytest.importorskip("uvloop")
    service = lab.start("--loop", "uvloop", wait=False)
    assert service.proc.wait(60) == 1
    assert "--loop asyncio" in service.text
    assert "scrimmage: scrimmage:" not in service.text
    # The same check also runs inside a request, so its message does not say "before".
    assert "; the service stops\n" in service.text


def test_a_plain_requests_waited_work_runs_and_work_it_left_running_meets_the_outside_rules(
    lab: Lab,
) -> None:
    service = lab.start(app="acme.service:served")
    name, headers = lab.open()
    with ThreadPoolExecutor() as pool:
        run = pool.submit(service.post, "/hold", headers=headers)  # stays open until the end
        assert service.post("/left-running") == (200, {"reply": "started"})
        _, reply = run.result(60)
    assert reply["seen"] == [
        "waited for: ran",
        "background: ran",
        "left running: ScrimmageRefused",
    ]
    lines = lab.lines(name)
    (refused,) = [x for x in lines if x.get("reason") == "orphan"]
    assert refused["call"] == "tool:check_inventory"
    assert refused["outside"] is True
    assert "background_entry" in refused
    for line in lines:
        jsonschema.validate(line, RECORD_SCHEMA)


def test_a_sync_endpoint_finds_its_plan_through_anyio(
    lab: Lab, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    service = lab.start(OPENAI_BASE_URL=fake_openai(ACME).base_url, OPENAI_API_KEY="test")
    mocks = (
        Mock("tool:get_order", "shipped, Oct 30", None),
        Mock("tool:get_stock", {"sku": "SKU-42", "count": 12}, "acme.models:Stock"),
    )
    # The openai client runs uname to name its machine.
    name, headers = lab.open(mocks, real=("tool:check_inventory", "process:uname"))
    status, _ = service.post("/chat-sync", {"message": "Where is order 1234?"}, headers)
    assert status == 200
    assert [x["action"] for x in lab.lines(name) if x.get("call") == "tool:get_order"] == ["mock"]


def test_mcp_tools_listed_at_startup_are_seen_by_a_run(
    lab: Lab, tmp_path: Path, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    model = fake_openai(["acme_answer"])
    service = lab.start(
        app="acme.service_mcp:app",
        OPENAI_BASE_URL=model.base_url,
        OPENAI_API_KEY="test",
        DOCS_SERVER=str(Path(fakes.__file__).parent / "docs_server.py"),
        DOCS_LOG=str(tmp_path / "docs.log"),
    )
    name, headers = lab.open(real=("process:uname",))
    status, _ = service.post("/chat", {"message": "Where is order 1234?"}, headers)
    assert status == 200
    assert "search" in [tool["function"]["name"] for tool in model.requests[0]["tools"]]
    lines = lab.lines(name)
    assert [x["action"] for x in lines if x.get("call") == "model:openai"] == ["real"]
    assert "unseen_tool" not in [x.get("reason") for x in lines]


# The tests below run `scrimmage test` against a service.

MOCK_ORDER = """
[[test.mock]]
call    = "tool:get_order"
returns = "shipped, Oct 30"
"""
MOCK_STOCK = """
[[test.mock]]
call    = "tool:get_stock"
returns = {sku = "SKU-42", count = 12}
"""


def a_test(
    name: str, question: str = "Where is order 1234?", mocks: str = MOCK_ORDER + MOCK_STOCK
) -> str:
    return f"""
[[test]]
name     = "{name}"
question = "{question}"
expect   = ["shipped"]
{mocks}"""


# Bench.test fills in the words in capitals.
FILE = """[agent]
service = "http://127.0.0.1:PORTPATH"
body    = {message = "{question}", session = "{session}"}
answer  = "ANSWER"
tools   = TOOL_LIST
real    = ["tool:check_inventory", "process:uname"]
model_hosts = [{host = "127.0.0.1", provider = "openai"}]
runs = RUNS
run_timeout = TIMEOUT
record_grace_s = GRACE
record_wait_s = WAIT
EXTRA
""" + a_test("order-status")


def reset(connection: socket.socket) -> None:
    """Close a connection as a crashed process or a port with nothing behind it does."""
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    os.close(connection.detach())


class LocalServer:
    """An HTTP server in this process. It calls answer with each POST request and its body."""

    def __init__(self, answer: Callable[[BaseHTTPRequestHandler, bytes], None]) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                answer(self, self.rfile.read(int(self.headers.get("content-length") or 0)))

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


def send_reply(
    request: BaseHTTPRequestHandler, status: int, headers: dict[str, str], body: bytes
) -> None:
    request.send_response(status)
    for name, value in headers.items():
        request.send_header(name, value)
    request.end_headers()
    request.wfile.write(body)


class Forwarder(LocalServer):
    """A proxy in front of the service.

    drop removes every x-scrimmage header. runs_to is the port that gets the requests of runs.
    resets says for the run header of a request whether to reset its connection.
    """

    def __init__(
        self,
        service_port: int,
        *,
        drop: bool = False,
        runs_to: int | None = None,
        resets: Callable[[str], bool] = lambda run: False,
    ) -> None:
        self.service_port, self.drop, self.runs_to, self.resets = (
            service_port,
            drop,
            runs_to,
            resets,
        )
        self.seen: list[str] = []  # the run header of each request
        self.times: list[float] = []  # when each request came
        super().__init__(self.forward)

    def runs_seen(self) -> list[str]:
        return [run for run in self.seen if run.startswith("run-")]

    def forward(self, request: BaseHTTPRequestHandler, body: bytes) -> None:
        run = request.headers.get("x-scrimmage-run", "")
        self.seen.append(run)
        self.times.append(time.monotonic())
        if self.resets(run):
            reset(request.connection)
            return
        headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower() not in ("host", "connection")
            and not (self.drop and name.lower().startswith("x-scrimmage-"))
        }
        port = self.service_port
        if self.runs_to is not None and run.startswith("run-"):
            port = self.runs_to
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            connection.request("POST", request.path, body, headers)
            reply = connection.getresponse()
            data = reply.read()
        finally:
            connection.close()
        own = ("connection", "transfer-encoding", "date", "server")  # this proxy sends its own
        kept = {name: value for name, value in reply.getheaders() if name.lower() not in own}
        send_reply(request, reply.status, kept, data)


class Ungated(LocalServer):
    """A service without Scrimmage that gives every request the same reply."""

    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        headers = {"content-length": str(len(body)), **headers}
        super().__init__(lambda request, _: send_reply(request, status, headers, body))


class Bench(Services):
    """Services with a fake model, for tests that run scrimmage test in this process."""

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self.fake = FakeOpenAI(ACME)
        self.fake.start()
        super().__init__(
            tmp_path,
            control=f"http://127.0.0.1:{free_port()}",
            token=secrets.token_hex(32),
            OPENAI_BASE_URL=self.fake.base_url,
            OPENAI_API_KEY="test",
        )
        self.monkeypatch, self.capsys = monkeypatch, capsys
        monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", str(self.token_file))
        monkeypatch.setenv("SCRIMMAGE_CONTROL_URL", self.control)
        self.closers: list[Any] = []  # what to close before the services stop

    def test(
        self,
        port: int,
        path: str = "/chat",
        *,
        runs: int = 1,
        answer: str = "reply",
        grace: float = 0.2,
        wait: float = 10.0,
        tests: str = "",
        json_out: bool = False,
        parallel: int = 1,
        timeout: int = 30,
    ) -> tuple[int, str]:
        """Run scrimmage test, and return its exit code and output."""
        text = FILE
        for word, value in (
            ("PORT", port),
            ("PATH", path),
            ("EXTRA", f"parallel = {parallel}"),
            ("TOOL_LIST", json.dumps(TOOLS.split(","))),
            ("RUNS", runs),
            ("ANSWER", answer),
            ("TIMEOUT", timeout),
            ("WAIT", wait),
            ("GRACE", grace),
        ):
            text = text.replace(word, str(value))
        settings = self.root / "service.toml"
        settings.write_text(text + tests)
        self.capsys.readouterr()
        code = main(["test", str(settings), *(["--json"] if json_out else [])])
        output = self.capsys.readouterr()
        return code, output.out + output.err

    def summaries(self) -> dict[str, dict[str, Any]]:
        """The summary of each record, by the name of its run."""
        records = (self.root / "scrimmage-runs").glob("*/*.jsonl")
        return {path.stem: self.lines(path.stem)[-1].get("summary") or {} for path in records}

    def run_summaries(self) -> list[dict[str, Any]]:
        """The summaries of the runs, without the setup request."""
        return [s for name, s in self.summaries().items() if name.startswith("run-")]

    def lines(self, name: str) -> list[dict[str, Any]]:
        path = next((self.root / "scrimmage-runs").glob(f"*/{name}.jsonl"))
        return [json.loads(line) for line in path.read_text().splitlines()]

    def close(self) -> None:
        for closer in self.closers:
            closer.close()
        super().close()
        self.fake.stop()


@pytest.fixture
def bench(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Iterator[Bench]:
    made = Bench(tmp_path, monkeypatch, capsys)
    try:
        yield made
    finally:
        made.close()


def test_a_service_test_answers_its_runs_and_keeps_the_setup_record(bench: Bench) -> None:
    service = bench.start()
    code, output = bench.test(service.port, runs=2)
    assert code == 0, output
    assert [s["outcome"] for s in bench.run_summaries()] == ["answered"] * 2
    (setup,) = [name for name in bench.summaries() if name.startswith("setup-")]
    for line in bench.lines(setup):
        validator("record").validate(line)


def a_service_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, address: str = "127.0.0.1:9"
) -> runner.Runner:
    """A runner whose service is at an address where nothing answers."""
    token = tmp_path / "token"
    token.write_text(secrets.token_hex(32))
    token.chmod(0o600)
    monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", str(token))
    monkeypatch.setenv("SCRIMMAGE_CONTROL_URL", f"http://127.0.0.1:{free_port()}")
    path = tmp_path / "service.toml"
    path.write_text(
        f"""[agent]
service = "http://{address}/chat"
body = {{message = "{{question}}"}}
answer = "reply"
record_grace_s = 30
record_wait_s = 30
"""
        + a_test("order-status", mocks="")
    )
    return runner.Runner(config.load(path))


@pytest.fixture
def make_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., runner.Runner]]:
    made: list[runner.Runner] = []

    def make(address: str = "127.0.0.1:9") -> runner.Runner:
        made.append(a_service_runner(tmp_path, monkeypatch, address))
        return made[-1]

    yield make
    for each in made:
        each.server.server.server_close()


def test_ctrl_c_ends_the_wait_for_a_service_to_listen(
    make_runner: Callable[..., runner.Runner], capsys: pytest.CaptureFixture[str]
) -> None:
    waiting = make_runner()
    with ThreadPoolExecutor() as pool:
        result = pool.submit(waiting.check_service)
        eventually(lambda: "waiting for 127.0.0.1:9 to listen" in capsys.readouterr().err)
        # The runner does these two steps on Ctrl-C.
        waiting.stop_flag.append("SIGINT")
        waiting.cancel()
        with pytest.raises(runner.Interrupted, match="SIGINT"):
            result.result(5)


def test_an_address_that_cannot_be_reached_is_named_as_that(
    make_runner: Callable[..., runner.Runner],
) -> None:
    with pytest.raises(service_client.Setup, match="cannot reach the service's address") as stopped:
        make_runner("no-such-host.invalid:8765").check_service()
    assert stopped.value.code == 3


def test_an_address_whose_connection_times_out_is_asked_again_and_named_as_that(
    make_runner: Callable[..., runner.Runner], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "READY_S", 3.0)
    began = time.monotonic()
    # This port has room for one waiting connection. Linux drops the next ones, as a firewall does.
    with (
        socket.create_server(("127.0.0.1", 0), backlog=0) as full,
        socket.create_connection(full.getsockname()),
        pytest.raises(service_client.Setup, match="timed out") as stopped,
    ):
        make_runner(f"127.0.0.1:{full.getsockname()[1]}").check_service()
    assert stopped.value.code == 3
    assert "a firewall may drop it" in str(stopped.value)
    assert time.monotonic() - began < 10  # each try takes 2 seconds, not 30


def test_a_record_wait_counts_from_the_reply_and_a_cancel_ends_every_one(
    make_runner: Callable[..., runner.Runner],
) -> None:
    waiting = make_runner()
    for name in ("run-00000000000a", "run-00000000000b"):
        waiting.server.open_run(name, "baseline", {"run": name}, service=True)
        waiting.server.runs[name].claimed_by = "a worker"  # it never sends its last batch
    began = time.monotonic()
    waiting.wait_record("run-00000000000a", replied=began - 100)
    assert time.monotonic() - began < 1

    with ThreadPoolExecutor() as pool:
        result = pool.submit(waiting.wait_record, "run-00000000000b", replied=time.monotonic())
        time.sleep(0.2)  # let the wait of 60 seconds start
        assert not result.done()
        waiting.cancel()
        result.result(5)


def test_a_test_started_with_its_service_waits_for_the_service_to_listen(bench: Bench) -> None:
    service = bench.start(workers=2, wait=False)
    code, output = bench.test(service.port)
    assert code == 0, output + service.text


def test_a_service_that_never_listens_stops_the_test_naming_that(bench: Bench) -> None:
    bench.monkeypatch.setattr(runner, "READY_S", 0.5)
    code, output = bench.test(free_port())
    assert code == 3
    assert "nothing listens at the service's address" in output


def test_a_port_that_resets_connections_until_the_app_listens_is_asked_again(bench: Bench) -> None:
    """The published port of a container takes connections before the app inside listens."""
    proxy = Forwarder(bench.start().port, resets=lambda run: len(proxy.seen) <= 3)
    bench.closers.append(proxy)
    code, output = bench.test(proxy.port)
    assert code == 0, output
    assert [run.partition("-")[0] for run in proxy.seen] == ["probe"] * 4 + ["setup", "run"]


def test_a_port_that_always_resets_stops_the_test_naming_it_after_the_wait(bench: Bench) -> None:
    bench.monkeypatch.setattr(runner, "READY_S", 1.0)
    proxy = Forwarder(free_port(), resets=lambda run: True)
    bench.closers.append(proxy)
    code, output = bench.test(proxy.port)
    assert code == 3
    assert "took the probe's connection but gave no reply" in output
    assert "published port can accept a connection before the app inside listens" in output
    assert len(proxy.seen) > 2


def test_a_reset_after_part_of_a_reply_is_final_at_once(bench: Bench) -> None:
    requests: list[bytes] = []

    def answer_in_part(request: BaseHTTPRequestHandler, body: bytes) -> None:
        requests.append(body)
        send_reply(request, 200, {"content-length": "100"}, b"abc")
        reset(request.connection)

    server = LocalServer(answer_in_part)
    bench.closers.append(server)
    code, output = bench.test(server.port)
    assert code == 3
    assert "took the probe's connection but gave no reply" in output
    assert "published port" not in output
    assert len(requests) == 1


def test_a_run_request_that_is_reset_is_not_sent_again(bench: Bench) -> None:
    """The first request may have made a real write already."""
    proxy = Forwarder(bench.start().port, resets=lambda run: run.startswith("run-"))
    bench.closers.append(proxy)
    code, output = bench.test(proxy.port, json_out=True)
    assert code == 3
    assert len(proxy.runs_seen()) == 1
    report = json.loads(output)
    assert report["status"] == "infra"
    assert [run["outcome"] for run in report["rows"][0]["run_details"]] == ["infrastructure error"]


def test_a_proxy_that_drops_the_header_stops_the_runner_before_any_test_request(
    bench: Bench,
) -> None:
    proxy = Forwarder(bench.start().port, drop=True)
    bench.closers.append(proxy)
    code, output = bench.test(proxy.port, path="/echo")  # /echo answers 200 to anything
    assert code == 3
    assert "x-scrimmage-run does not reach Scrimmage" in output
    (request,) = proxy.seen
    assert request.startswith("probe-")


def test_a_probe_reply_with_a_forged_signature_stops_the_runner(bench: Bench) -> None:
    report = {"gates": ["asgi"], "tools": sorted(t.rpartition(":")[2] for t in TOOLS.split(","))}
    headers = {**JSON_TYPE, "x-scrimmage-probe": "report", "x-scrimmage-signature": "0" * 64}
    forger = Ungated(200, headers, json.dumps(report).encode())
    bench.closers.append(forger)
    code, output = bench.test(forger.port)
    assert code == 3
    assert "x-scrimmage-run does not reach Scrimmage" in output


def test_a_probe_signed_with_another_token_reaches_the_app_and_the_runner_stops(
    bench: Bench,
) -> None:
    service = bench.start()
    unsigned = {"x-scrimmage-probe": "1", "x-scrimmage-run": "probe-0123456789ab"}
    status, reply = service.post("/echo", headers=unsigned)
    assert status == 200
    assert not [name for name, _ in reply["headers"] if name.startswith("x-scrimmage")]

    bench.token_file.write_text(secrets.token_hex(32))  # only the runner reads this one
    code, output = bench.test(service.port, path="/echo")
    assert code == 3
    assert "its token differs" in output


def run_without_scrimmage(
    bench: Bench, status: int, headers: dict[str, str], body: bytes
) -> tuple[int, str, Forwarder]:
    """Run a test of three runs whose run requests reach a server without Scrimmage."""
    other = Ungated(status, {**JSON_TYPE, **headers}, body)
    proxy = Forwarder(bench.start().port, runs_to=other.port)
    bench.closers += [proxy, other]
    code, output = bench.test(proxy.port, runs=3)
    return code, output, proxy


@pytest.mark.parametrize(
    "headers", [{}, {"x-scrimmage-error": "claimed"}], ids=["plain", "with the error header"]
)
def test_an_answer_from_a_process_without_scrimmage_stops_the_test(
    bench: Bench, headers: dict[str, str]
) -> None:
    code, output, proxy = run_without_scrimmage(bench, 200, headers, b'{"reply": "shipped"}')
    assert code == 3
    assert "its plan was never claimed" in output
    (run,) = proxy.runs_seen()  # the other two runs are not sent
    last_line = bench.lines(run.partition(".")[0])[-1]
    assert last_line["summary"]["outcome"] == "infrastructure error"
    assert last_line["summary"]["claimed_by"] is None
    jsonschema.validate(last_line, RECORD_SCHEMA)


def test_a_reply_that_is_almost_the_503_of_scrimmage_stops_the_test(bench: Bench) -> None:
    headers = {"x-scrimmage-error": "claimed", "x-other": "1"}
    code, output, _ = run_without_scrimmage(bench, 503, headers, b'{"error": "claimed"}')
    assert code == 3
    assert "its plan was never claimed" in output


def test_an_app_that_sends_x_scrimmage_error_itself_cannot_make_a_result(bench: Bench) -> None:
    """The reply is exactly the 503 of Scrimmage, so the test goes on."""
    code, _, proxy = run_without_scrimmage(
        bench, 503, {"x-scrimmage-error": "plan-unavailable"}, b'{"error": "plan-unavailable"}'
    )
    assert code == 3
    assert [s["outcome"] for s in bench.run_summaries()] == ["infrastructure error"] * 3
    assert len(proxy.runs_seen()) == 3


@pytest.mark.parametrize(
    ("env", "options", "exit_code", "messages"),
    [
        (
            {},
            {"path": "/lost"},
            3,
            ["context is lost on the agent's main path", "lost_context notice was seen"],
        ),
        ({"TEST_TOKEN": "tt-0123456789abcdef"}, {}, 2, ["got 401"]),
        ({}, {"answer": "missing"}, 2, ["got 200", "'missing'"]),
        ({}, {"path": "/stream-json"}, 2, ["text/event-stream"]),
        (
            {"SCRIMMAGE_TOOLS": "acme.tools:get_order"},
            {},
            2,
            [
                "the service gates the tools ['get_order']",
                f"SCRIMMAGE_TOOLS={TOOLS}",
                "SCRIMMAGE_ALLOW_IMPORTS=acme.",
            ],
        ),
    ],
    ids=["model call outside the run", "401", "no answer field", "streamed reply", "other tools"],
)
def test_a_service_that_is_set_up_wrong_stops_the_test_before_any_run(
    bench: Bench, env: dict[str, Any], options: dict[str, Any], exit_code: int, messages: list[str]
) -> None:
    service = bench.start(**env)
    code, output = bench.test(service.port, **options)
    assert code == exit_code
    assert [message for message in messages if message not in output] == []
    assert bench.run_summaries() == []


def test_the_token_and_control_url_come_from_the_runners_environment(bench: Bench) -> None:
    unused_port = 9
    bench.token_file.write_text("short")
    code, output = bench.test(unused_port)
    assert code == 2
    assert "under 32 characters" in output

    bench.token_file.write_text(secrets.token_hex(32))
    bench.token_file.chmod(0o644)
    code, output = bench.test(unused_port)
    assert code == 2
    assert "must be 600" in output

    bench.token_file.chmod(0o600)
    bench.monkeypatch.setenv("SCRIMMAGE_CONTROL_URL", "http://0.0.0.0:7711")
    code, output = bench.test(unused_port)
    assert code == 2
    assert "must be http://127.0.0.1:port" in output

    with socket.create_server(("127.0.0.1", 0)) as taken:
        url = f"http://127.0.0.1:{taken.getsockname()[1]}"
        bench.monkeypatch.setenv("SCRIMMAGE_CONTROL_URL", url)
        code, output = bench.test(unused_port)
    assert code == 3
    assert "cannot be bound" in output


def test_a_token_of_32_characters_is_taken_by_the_runner_and_the_service_and_31_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop(message: str) -> NoReturn:
        raise SystemExit(message)

    monkeypatch.setattr(bootstrap, "service_stop", stop)  # the real one ends this process
    path = tmp_path / "token"
    path.touch(mode=0o600)
    monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", str(path))

    token = "a" * 32
    path.write_text(token + "\n")
    assert service_client.runner_token() == token
    assert bootstrap.read_token_file(str(path)) == token

    path.write_text("a" * 31 + "\n")
    with pytest.raises(service_client.Setup, match="under 32 characters"):
        service_client.runner_token()
    with pytest.raises(SystemExit, match="under 32 characters"):
        bootstrap.read_token_file(str(path))


def test_run_timeout_ends_the_run_and_the_next_gated_call_in_the_service_fails(
    bench: Bench,
) -> None:
    service = bench.start()
    slow = a_test("slow", question="slow: where is order 1234?", mocks="")
    code, output = bench.test(service.port, path="/slow", timeout=2, tests=slow)
    assert code == 2
    assert "slow baseline: 1 timed out" in output
    assert sorted(s["outcome"] for s in bench.run_summaries()) == ["answered", "timed out"]
    # The service still works on that request. Its next tool call comes after the run's time.
    assert service.post("/go-on") == (200, {"seen": ["ScrimmageTimeLimit"]})


def test_the_parallel_slot_frees_at_the_reply_and_the_record_wait_runs_beside_the_next_run(
    bench: Bench,
) -> None:
    proxy = Forwarder(bench.start().port)
    bench.closers.append(proxy)
    code, output = bench.test(proxy.port, runs=2, grace=2.0, parallel=1, tests=a_test("again"))
    assert code == 0, output
    assert [s["outcome"] for s in bench.run_summaries()] == ["answered"] * 4
    sent = [
        (bench.lines(run.partition(".")[0])[0]["test"], at)
        for run, at in zip(proxy.seen, proxy.times, strict=True)
        if run.startswith("run-")
    ]
    (first_test, first_at), (second_test, second_at), *_ = sent
    # The other test starts at the reply. It does not wait for the 2 seconds of grace.
    assert second_test != first_test
    assert second_at - first_at < 1.5
    # The next run of the same test waits until the grace is over.
    next_at = next(at for test, at in sent[1:] if test == first_test)
    assert next_at - first_at >= 2.0


def test_a_slow_background_task_lands_in_the_record_within_the_grace(bench: Bench) -> None:
    service = bench.start()
    # The app calls the tool half a second after its reply.
    code, output = bench.test(service.port, path="/background", grace=2.0)
    assert code == 0, output
    (run,) = [name for name in bench.summaries() if name.startswith("run-")]
    late = [x["action"] for x in bench.lines(run) if x.get("call") == "tool:check_inventory"]
    assert late == ["real"]


@pytest.mark.parametrize("path", ["/late-request", "/late-background"])
def test_a_notice_after_the_run_has_closed_is_on_stderr_once(bench: Bench, path: str) -> None:
    service = bench.start()
    bench.test(service.port, path=path)
    eventually(lambda: f"{path[1:]}-sent" in service.text)
    (run,) = [name for name in bench.summaries() if name.startswith("run-")]
    notice = "http.client sent a GET request to 127.0.0.1 around the gate"
    assert service.text.count(notice) == 1
    assert re.search(rf"{notice}.*\(in run {run}", service.text)
    assert "ungated" not in [x.get("notice") for x in bench.lines(run)]


def test_a_missing_last_batch_is_an_infrastructure_error_after_the_wait(bench: Bench) -> None:
    service = bench.start()
    dies = a_test("dies", question="please die, order 1234?")  # the worker exits after its reply
    code, output = bench.test(service.port, path="/dies", tests=dies)
    assert code == 3, output
    (run,) = [
        name
        for name in bench.summaries()
        if name.startswith("run-") and bench.lines(name)[0]["test"] == "dies"
    ]
    summary = bench.summaries()[run]
    assert summary["outcome"] == "infrastructure error"
    assert summary["incomplete"] is True


def test_a_full_cap_gives_infrastructure_errors_and_the_test_does_not_stop(bench: Bench) -> None:
    """Eight slow claims fill the control slots of the service, so the ninth gets a 503."""
    service = bench.start()
    handle = ControlServer.handle

    def slow_claims(self: ControlServer, method: str, path: str, headers: Any, body: bytes) -> Any:
        if path == "/v1/claims" and b'"run-' in body:
            time.sleep(1)
        return handle(self, method, path, headers, body)

    bench.monkeypatch.setattr(ControlServer, "handle", slow_claims)
    more = "".join(a_test(f"order-status-{number}") for number in range(8))
    code, output = bench.test(service.port, tests=more, parallel=9)
    assert code == 3
    outcomes = [s["outcome"] for s in bench.run_summaries()]
    assert len(outcomes) == 9
    assert "infrastructure error" in outcomes
    assert "its plan was never claimed" not in output


def test_a_refused_call_stops_its_row_and_the_service_keeps_serving(bench: Bench) -> None:
    service = bench.start()
    unmocked = a_test("no-stock-mock", mocks=MOCK_ORDER)
    code, output = bench.test(service.port, runs=4, tests=unmocked, parallel=2)
    assert code == 2, output
    assert [s.get("outcome") for s in bench.run_summaries()].count("refused call") == 1
    assert service.post("/echo")[0] == 200


def test_control_load_reaches_the_summary_the_report_and_json(bench: Bench) -> None:
    service = bench.start()
    code, output = bench.test(service.port, json_out=True)
    assert code == 0
    report = json.loads(output[: output.rindex("}") + 1])
    validator("cli").validate(report)
    (row,) = report["rows"]
    (run,) = row["run_details"]
    assert isinstance(run["control_p99_ms"], int | float)
    for found in (run, row, bench.summaries()[run["run"]]):
        assert found["control_busy"] == 0
        assert found["control_p99_ms"] == run["control_p99_ms"]

    # The table names the load only when the control server was busy.
    served_result = runner.Runner.served_result

    def busy_result(self: runner.Runner, *args: Any) -> runner.RunResult:
        result = served_result(self, *args)
        result.control_busy, result.control_p99_ms = 3, 42.5
        return result

    bench.monkeypatch.setattr(runner.Runner, "served_result", busy_result)
    code, output = bench.test(service.port)
    assert code == 0
    assert "order-status baseline: control: 3 busy, p99 42.5 ms" in output
