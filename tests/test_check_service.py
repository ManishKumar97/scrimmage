"""Tests of scrimmage check --service, and of a service whose probe reply cannot be used."""

import asyncio
import contextlib
import dataclasses
import json
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from ports import free_port
from scrimmage import asgi_gate, config, protocol, service_client, versions
from scrimmage.control import ControlServer
from service_harness import Reply, Service, drive
from test_cli_json import messages, run_in_this_process, validate
from test_service import TOOLS, Bench, bench

pytestmark = pytest.mark.slow
__all__ = ["bench"]  # a fixture, used by name

VERSION = versions.installed()
LABELS = ["service", "version", "python", "tools", "control", "notices"]
CLOCK_MESSAGE = "set both from the same NTP source"
SETTINGS = f"""
[agent]
service = "http://127.0.0.1:PORT/chat"
body = {{message = "{{question}}"}}
answer = "reply"
tools = {json.dumps(TOOLS.split(","))}

[[test]]
name = "order-status"
question = "Where is order 1234?"
expect = ["shipped"]
"""
# The example service, with the path of every request that reaches the app written to a file.
LOGGED_APP = """
from acme.service import app as example

async def app(scope, receive, send):
    if scope["type"] == "http":
        with open("requests.log", "a") as log:
            log.write(scope["path"] + "\\n")
    await example(scope, receive, send)
"""


def start_logged_service(bench: Bench) -> int:
    """Start the example service with its request log and return its port."""
    (bench.root / "logged.py").write_text(LOGGED_APP)
    (bench.root / "requests.log").touch()
    return bench.start(app="logged:app").port


def app_requests(bench: Bench) -> list[str]:
    return (bench.root / "requests.log").read_text().splitlines()


def write_settings(bench: Bench, port: int) -> Path:
    path = bench.root / "service.toml"
    path.write_text(SETTINGS.replace("PORT", str(port)))
    return path


def run_check(bench: Bench, port: int, *flags: str) -> subprocess.CompletedProcess[str]:
    settings = write_settings(bench, port)
    return run_in_this_process(["check", str(settings), *flags], bench.capsys)


def read_report(output: str) -> list[tuple[str, str]]:
    """Return the label and text of each line after the last blank line."""
    lines = output.split("\n\n")[-1].splitlines()
    return [(line[:12].strip(), line[12:]) for line in lines]


class ShiftedClock:
    """The time module with its wall clock moved."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)

    def time(self) -> float:
        return time.time() + self.seconds


@pytest.fixture
def temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty folder that Scrimmage uses as the system's temporary folder."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


# The report


def test_check_service_reports_what_the_service_said_and_leaves_nothing(
    bench: Bench, temp_folder: Path
) -> None:
    port = start_logged_service(bench)
    result = run_check(bench, port, "--service")
    assert result.returncode == 0, result.stderr

    report = read_report(result.stdout)
    assert [label for label, _ in report] == LABELS
    text = dict(report)
    (pid,) = bench.services[0].workers()
    address = re.escape(f"POST http://127.0.0.1:{port}/chat")
    assert re.fullmatch(rf"{address}   gated \(.*asgi.*\), pid {pid}", text["service"])
    assert text["version"] == f"scrimmage {VERSION} in the service and here"
    python = " ".join(sys.version.split())
    assert re.fullmatch(rf"{re.escape(python)} at /.+", text["python"])
    tools = "check_inventory, get_order, get_stock, refund_order"
    assert text["tools"] == f"{tools}   (match the file)"
    reached = re.escape(f"{bench.control} reached, no TLS, on this machine, this runner, ")
    assert re.fullmatch(rf"{reached}\d+ ms", text["control"])
    assert text["notices"] == "none"

    assert app_requests(bench) == []
    assert bench.fake.requests == []
    assert not (bench.root / "scrimmage-runs").exists()
    assert list(temp_folder.iterdir()) == []


def test_check_service_json_holds_the_same_report(bench: Bench) -> None:
    service = bench.start()
    result = run_check(bench, service.port, "--service", "--json")
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 0
    assert document["status"] == "ok"
    assert document["warnings"] == []

    report = document["service"]
    assert report["url"] == f"http://127.0.0.1:{service.port}/chat"
    assert "asgi" in report["gates"]
    assert [report["pid"]] == service.workers()
    assert report["sdk"] == report["runner_sdk"] == VERSION
    assert report["python"] == sys.version
    assert Path(report["executable"]).is_absolute()
    assert report["tools"] == ["check_inventory", "get_order", "get_stock", "refund_order"]
    assert report["tools_match"] is True
    assert report["control"]["reached"] is True
    assert report["control"]["url"] == bench.control
    assert report["notices"] == []


def test_one_problem_does_not_hide_another(bench: Bench) -> None:
    service = bench.start(SCRIMMAGE_TOOLS="acme.tools:get_order")
    bench.monkeypatch.setattr(versions, "installed", lambda: "9.9.9")
    wrong_version = (
        f"the service runs scrimmage {VERSION} and this runner is 9.9.9; "
        "install scrimmage 9.9.9 in the service"
    )
    wrong_tools = "the service gates the tools ['get_order'], and this file lists"

    result = run_check(bench, service.port, "--service")
    assert result.returncode == 2
    report = read_report(result.stdout)
    assert [label for label, _ in report] == LABELS
    assert dict(report)["version"] == wrong_version
    assert dict(report)["tools"].startswith(wrong_tools)
    assert result.stdout.count(wrong_version) == 1

    result = run_check(bench, service.port, "--service", "--json")
    document = json.loads(result.stdout)
    assert result.returncode == document["exit"] == 2
    version_mistake, tools_mistake = messages(document, "mistakes")
    assert version_mistake == wrong_version
    assert tools_mistake.startswith(wrong_tools)
    assert document["service"]["tools_match"] is False


def test_check_without_the_service_flag_never_contacts_the_service(bench: Bench) -> None:
    with socket.create_server(("127.0.0.1", 0)) as service:
        result = run_check(bench, service.getsockname()[1])
        assert result.returncode == 0, result.stderr
        service.setblocking(False)
        with pytest.raises(BlockingIOError):  # no connection is waiting
            service.accept()


@pytest.mark.parametrize(
    ("variable", "message"),
    [
        ("SCRIMMAGE_TOKEN_FILE", "reads its token from SCRIMMAGE_TOKEN_FILE, which is not set"),
        ("SCRIMMAGE_CONTROL_URL", "SCRIMMAGE_CONTROL_URL '' must be http://127.0.0.1:port"),
    ],
)
def test_a_missing_variable_is_named_and_leaves_no_temporary_files(
    bench: Bench, temp_folder: Path, variable: str, message: str
) -> None:
    bench.monkeypatch.delenv(variable)
    result = run_check(bench, free_port(), "--service")
    assert result.returncode == 2
    assert message in result.stderr
    assert list(temp_folder.iterdir()) == []


def test_a_control_port_in_use_leaves_no_temporary_files(bench: Bench, temp_folder: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as other:
        control = f"http://127.0.0.1:{other.getsockname()[1]}"
        bench.monkeypatch.setenv("SCRIMMAGE_CONTROL_URL", control)
        result = run_check(bench, free_port(), "--service")
    assert result.returncode == 3
    assert "cannot be bound" in result.stderr
    assert list(temp_folder.iterdir()) == []


def test_strict_is_not_an_option(bench: Bench) -> None:
    with pytest.raises(SystemExit) as stop:
        run_check(bench, free_port(), "--service", "--strict")
    assert stop.value.code == 2
    assert "unrecognized arguments: --strict" in bench.capsys.readouterr().err


# A clock more than 60 seconds off


def test_a_probe_outside_the_window_gets_a_signed_clock_reply_with_no_time_and_exit_3_naming_ntp(
    bench: Bench,
) -> None:
    port = start_logged_service(bench)
    agent = config.load(write_settings(bench, port)).agent
    for seconds in (65, -70):
        bench.monkeypatch.setattr(service_client, "time", ShiftedClock(seconds))
        probed = service_client.probe(agent, bench.token_file.read_text())
        assert probed.clock_refused  # set only when the signature is right
        assert probed.reply.status == 409
        assert json.loads(probed.reply.body) == {"error": "clock"}

        result = run_check(bench, port, "--service")
        assert result.returncode == 3
        assert CLOCK_MESSAGE in result.stderr
        exit_code, output = bench.test(port)
        assert exit_code == 3
        assert CLOCK_MESSAGE in output
    assert app_requests(bench) == []
    assert bench.fake.requests == []


def test_a_replayed_stale_probe_is_answered_as_documented(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"from the app"})

    with contextlib.closing(Service(tmp_path / "records")) as service:
        signed = protocol.request_headers(service.token, "POST", "/chat", b"", time.time() - 65)
        probe = {"x-scrimmage-run": "probe-0123456789ab", "x-scrimmage-probe": "1", **signed}
        headers = [(name.lower().encode(), value.encode()) for name, value in probe.items()]
        clock_body = b'{"error": "clock"}'
        signature = protocol.sign_reply(service.token, signed[protocol.SIGNATURE], 409, clock_body)

        def send_probe() -> Reply:
            return asyncio.run(drive(asgi_gate.Entry(app), headers=headers, body=b""))

        first = send_probe()
        assert (first.status, first.body) == (409, clock_body)
        assert first.headers["x-scrimmage-probe"] == "clock"
        assert first.headers[protocol.SIGNATURE.lower()] == signature

        # The same worker remembers the probe, so the replay is a plain request to the app.
        replayed = send_probe()
        assert (replayed.status, replayed.body) == (200, b"from the app")
        assert "x-scrimmage-probe" not in replayed.headers

        # Another worker has not seen it.
        other_worker = dataclasses.replace(service.gate, nonces=protocol.NonceStore())
        with monkeypatch.context() as patch:
            patch.setattr(asgi_gate, "GATE", other_worker)
            assert send_probe() == first

        # The same worker forgets it after 120 seconds.
        monkeypatch.setattr(asgi_gate, "time", ShiftedClock(130))
        assert send_probe() == first


def test_a_clock_jump_after_the_probe_stops_the_test_at_the_first_run(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    claims: list[str] = []
    handle = ControlServer.handle

    def jump_at_second_claim(
        server: ControlServer, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, dict[str, object]]:
        if path == "/v1/claims":
            claims.append(json.loads(body)["run"])
            if len(claims) == 2:
                server.clock = lambda: time.time() + 300
        return handle(server, method, path, headers, body)

    monkeypatch.setattr(ControlServer, "handle", jump_at_second_claim)
    exit_code, output = bench.test(start_logged_service(bench), runs=2)
    assert exit_code == 3
    setup, run = claims  # the second run was never sent
    assert setup.startswith("setup-")
    (line,) = [line for line in output.splitlines() if CLOCK_MESSAGE in line]
    assert line.startswith(f"scrimmage: {run} was refused: the service's clock")
    assert "answered 503" not in output
    assert app_requests(bench) == ["/chat"]  # the setup request only


# A probe reply that is too long or too slow


class BadReplies(BaseHTTPRequestHandler):
    """Sends a reply with no end, or sends its headers or its body one byte at a time."""

    def do_POST(self) -> None:
        headers = b"HTTP/1.1 200 OK\r\ncontent-length: 400000000\r\n\r\n"
        with contextlib.suppress(OSError):  # the client closed the connection
            if self.path == "/slow-headers":
                self.send_slowly(headers)
                return
            self.wfile.write(headers)
            if self.path == "/slow-body":
                self.send_slowly(b"x" * 60)
                return
            while True:
                self.wfile.write(b"x" * 65536)

    def send_slowly(self, data: bytes) -> None:
        for byte in data:
            self.wfile.write(bytes([byte]))
            time.sleep(0.2)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def bad_service() -> Iterator[int]:
    """Run a service that sends BadReplies and return its port."""
    with ThreadingHTTPServer(("127.0.0.1", 0), BadReplies) as server:
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server.server_port
        server.shutdown()


def test_a_probe_reply_over_1_mib_is_cut(bench: Bench, bad_service: int) -> None:
    exit_code, output = bench.test(bad_service, "/endless")
    assert exit_code == 3
    assert "the service at POST /endless answered the probe with more than 1 MiB" in output
    assert "waiting for" not in output  # the probe is not sent again


@pytest.mark.parametrize("path", ["/slow-headers", "/slow-body"])
def test_a_slow_probe_reply_is_cut_at_the_deadline_of_the_whole_request(
    bench: Bench, bad_service: int, path: str
) -> None:
    bench.monkeypatch.setattr(service_client, "PROBE_S", 1.5)  # each single read may wait 30 s
    exit_code, output = bench.test(bad_service, path)
    assert exit_code == 3
    assert f"the service at POST {path} did not finish its reply to the probe" in output
    assert "within 1.5 s" in output
