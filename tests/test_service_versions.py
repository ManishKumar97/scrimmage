"""Tests that a service must run the runner's own Scrimmage version and reach the runner."""

import asyncio
import base64
import contextlib
import importlib.metadata
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from ports import free_port
from scrimmage import asgi_gate, control, protocol, service_client, tls, versions
from scrimmage import runner as running
from scrimmage.cert import make_certificates
from scrimmage.client import ControlClient
from scrimmage.control import ControlServer
from scrimmage.plan import Plan
from scrimmage.records import RecordStore
from service_harness import Service, drive
from test_service import BIN, Bench, Forwarder, bench

pytestmark = pytest.mark.slow
__all__ = ["bench"]  # a fixture, used by name

VERSION = versions.installed()
OTHER_VERSION = "0.1.0.dev3"
RUN = "run-0123456789ab"
HOST = "127.0.0.1"
TOKEN = "t" * 64


@pytest.fixture(scope="module")
def other_scrimmage(tmp_path_factory: pytest.TempPathFactory, pytestconfig: pytest.Config) -> Path:
    """Install Scrimmage as OTHER_VERSION with the example's libraries. Return its bin folder."""
    folder = tmp_path_factory.mktemp("other")
    source = folder / "scrimmage"
    shutil.copytree(
        pytestconfig.rootpath / "packages" / "scrimmage",
        source,
        ignore=shutil.ignore_patterns("__pycache__", "dist"),
    )
    subprocess.run(["uv", "version", "--frozen", OTHER_VERSION], cwd=source, check=True)
    subprocess.run(["uv", "venv", "-p", sys.executable, folder / "venv"], check=True)
    commands = folder / "venv" / "bin"
    libraries = [
        f"{name}=={importlib.metadata.version(name)}" for name in ("openai", "fastapi", "uvicorn")
    ]
    subprocess.run(
        ["uv", "pip", "install", "-p", commands / "python", source, *libraries],
        cwd=folder,
        check=True,
    )
    return commands


def against(bench: Bench, bin_dir: Path = BIN, *, control_url: str = "") -> tuple[int, str]:
    """Run scrimmage test against a service started from the given bin folder."""
    service = bench.start(bin_dir=bin_dir, SCRIMMAGE_CONTROL_URL=control_url or bench.control)
    return bench.test(service.port)


def sent_nothing(bench: Bench) -> None:
    """Check that no setup request and no run was sent. test_control_unreachable.py uses it too."""
    assert list((bench.root / "scrimmage-runs").glob("*/*.jsonl")) == []
    assert bench.fake.requests == []


# The version


def test_a_service_with_another_version_stops_the_test_before_any_request(
    bench: Bench, other_scrimmage: Path
) -> None:
    exit_code, output = against(bench, other_scrimmage)
    assert exit_code == 2
    assert (
        f"the service runs scrimmage {OTHER_VERSION} and this runner is {VERSION}; "
        f"install scrimmage {VERSION} in the service"
    ) in output
    sent_nothing(bench)


@pytest.mark.parametrize(
    ("in_service", "in_runner", "message"),
    [
        (
            "0.4.1",
            "0.4.0",
            "the service runs scrimmage 0.4.1 and this runner is 0.4.0; "
            "install scrimmage 0.4.0 in the service",
        ),
        (
            "",
            "0.4.0",
            "the service runs scrimmage no version and this runner is 0.4.0; "
            "install scrimmage 0.4.0 in the service",
        ),
        # A runner that is not installed as a package does not know its own version.
        (
            "unknown",
            "unknown",
            "the service runs scrimmage unknown and this runner has no package metadata; "
            "install scrimmage in the runner",
        ),
        # Control characters and long text from the service never reach the terminal.
        (
            "9\x1b[31m\n\x00red" + "1" * 500,
            "0.4.0",
            f"the service runs scrimmage 9[31mred{'1' * 56} and this runner is 0.4.0; "
            "install scrimmage 0.4.0 in the service",
        ),
    ],
    ids=["another", "empty", "both_unknown", "control_characters"],
)
def test_a_version_that_does_not_match_is_refused(
    monkeypatch: pytest.MonkeyPatch, in_service: str, in_runner: str, message: str
) -> None:
    monkeypatch.setattr(versions, "installed", lambda: in_runner)
    with pytest.raises(service_client.Setup) as stop:
        service_client.check_version({"sdk": in_service})
    assert stop.value.code == 2
    assert str(stop.value) == message


def test_the_same_version_runs_and_the_json_holds_the_ping(bench: Bench) -> None:
    service = bench.start()
    exit_code, output = bench.test(service.port, json_out=True)
    assert exit_code == 0, output
    document, _ = json.JSONDecoder().raw_decode(output)
    assert document["warnings"] == []
    assert "the service runs scrimmage" not in output
    assert document["claims_received"] == 2  # the setup request and the run
    ping = document["control_ping"]
    assert 0 <= ping.pop("rtt_ms") < 5000
    assert re.fullmatch("[0-9a-f]{16}", ping.pop("runner_id"))
    assert ping == {
        "reached": True,
        "tls": "none",
        "error": None,
        "detail": None,
        "url": bench.control,
    }


# A worker that asks for a run's plan


@pytest.fixture
def control_server(tmp_path: Path) -> Iterator[ControlServer]:
    """A running control server with one open run."""
    server = ControlServer(secrets.token_hex(32), RecordStore(tmp_path / "records"))
    server.open_run(RUN, "baseline", {"run": RUN}, service=True)
    server.start()
    yield server
    server.stop()


def test_a_claim_with_no_sdk_field_is_refused(control_server: ControlServer) -> None:
    client = ControlClient(control_server.url, control_server.token)
    claim: dict[str, object] = {"run": RUN, "proc": {"pid": 1}}
    for version in ({}, {"sdk": "unknown"}, {"sdk": 7}, {"sdk": "9.9.9"}):
        reply = client.request("POST", "/v1/claims", {**claim, **version})
        assert reply == (409, {"error": "version"})
    # None of them took the run, so the right version still can.
    status, reply = client.request("POST", "/v1/claims", {**claim, "sdk": VERSION})
    assert status == 200
    assert "plan" in reply


def test_a_worker_of_another_version_is_refused_at_its_first_claim_and_stops_the_test(
    bench: Bench, other_scrimmage: Path
) -> None:
    """The probe and the setup request reach a worker of the right version, the runs do not."""
    good = bench.start()
    other = bench.start(bin_dir=other_scrimmage)
    proxy = Forwarder(good.port, runs_to=other.port)
    bench.closers.append(proxy)
    exit_code, output = bench.test(proxy.port, runs=3)
    assert exit_code == 2
    assert (
        f"was refused: the service runs scrimmage {OTHER_VERSION} and this runner is {VERSION}; "
        f"install scrimmage {VERSION} in the service, in every process of it"
    ) in output
    runs = [name for name in proxy.seen if name.startswith("run-")]
    assert len(runs) == 1  # the other two were never sent


def test_a_plan_the_service_cannot_follow_ends_the_run_as_an_infrastructure_error(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan names a fault that the service's Scrimmage does not have."""
    to_json = Plan.to_json

    def with_unknown_fault(plan: Plan) -> dict[str, object]:
        document = to_json(plan)
        if plan.run.startswith("run-"):  # not the setup request
            document["faults"] = [{"call": "tool:get_order", "do": "melt", "when": "always"}]
        return document

    service = bench.start()
    monkeypatch.setattr(Plan, "to_json", with_unknown_fault)
    exit_code, output = bench.test(service.port)
    assert exit_code == 3
    assert "claims received 2" in output
    ((name, summary),) = [
        (name, summary) for name, summary in bench.summaries().items() if name.startswith("run-")
    ]
    assert f"{name}: the service's gate answered 503 plan-unavailable" in output
    assert summary["outcome"] == "infrastructure error"
    assert summary["model_calls"] == 0  # the agent never ran


def test_a_failed_probe_names_the_token_and_the_protocol_among_its_causes(
    bench: Bench,
) -> None:
    service = bench.start()
    proxy = Forwarder(service.port, drop=True)
    bench.closers.append(proxy)
    exit_code, output = bench.test(proxy.port)
    assert exit_code == 3
    assert "its token differs, or its SDK speaks another protocol version" in output


# The service's ping to the runner's control server


def probe_report(service: Service) -> dict[str, Any]:
    """Send the service a signed probe and return the startup report it answers with."""

    async def app(scope: Any, receive: Any, send: Any) -> None:
        raise AssertionError("a signed probe never reaches the app")

    signed = protocol.request_headers(service.token, "POST", "/chat", b"", time.time())
    probe = {
        "x-scrimmage-run": "probe-0123456789ab",
        "x-scrimmage-probe": "1",
        **signed,
    }
    headers = [(name.lower().encode(), value.encode()) for name, value in probe.items()]
    return json.loads(asyncio.run(drive(asgi_gate.Entry(app), headers=headers, body=b"")).body)


def test_a_ping_over_tls_says_the_certificate_was_verified(tmp_path: Path) -> None:
    files = make_certificates(tmp_path / "pki", ips=(HOST,))
    service = Service(
        tmp_path / "records",
        server_tls=tls.server_context(files.cert, files.key),
        client_tls=tls.client_context(files.ca),
    )
    with contextlib.closing(service):
        ping = probe_report(service)["control"]
    assert ping["reached"] is True
    assert ping["tls"] == "verified"
    assert ping["runner_id"] == service.server.runner_id
    assert ping["url"].startswith("https://")


def test_a_certificate_that_cannot_be_verified_names_the_error_and_the_fix(
    tmp_path: Path,
) -> None:
    trusted = make_certificates(tmp_path / "trusted", ips=(HOST,))
    used = make_certificates(tmp_path / "used", ips=(HOST,))
    service = Service(
        tmp_path / "records",
        server_tls=tls.server_context(used.cert, used.key),
        client_tls=tls.client_context(trusted.ca),
    )
    with contextlib.closing(service):
        report = probe_report(service)
    ping = report["control"]
    assert ping["reached"] is False
    assert ping["tls"] == "SSLCertVerificationError"
    assert ping["runner_id"] is None

    with pytest.raises(service_client.Setup) as stop:
        service_client.check_control(report, service.server.runner_id, asked_s=30.0)
    assert stop.value.code == 3
    message = str(stop.value)
    assert message.startswith(f"the service cannot reach the control server at {ping['url']}: ")
    assert "certificate verify failed" in message
    assert message.endswith("check SCRIMMAGE_CONTROL_CA")


def test_a_ping_that_was_never_sent_does_not_say_tls_was_verified() -> None:
    secure = ControlClient("https://127.0.0.1:9", TOKEN, ssl.create_default_context())
    plain = ControlClient("http://127.0.0.1:9", TOKEN)
    assert asgi_gate.unreached(secure, "busy")["tls"] == "not connected"
    assert asgi_gate.unreached(plain, "busy")["tls"] == "none"


def test_a_ping_answered_by_another_runner_stops_the_test(bench: Bench, tmp_path: Path) -> None:
    """Another runner with the same token listens at the address the service was given."""
    store = RecordStore(tmp_path / "other-records")
    other = ControlServer(bench.token_file.read_text(), store)
    other.start()
    exit_code, output = against(bench, control_url=other.url)
    other.stop()
    assert exit_code == 3
    assert f"answered as runner {other.runner_id}, not as this runner (" in output
    assert "another runner holds the same token" in output
    sent_nothing(bench)


def test_a_ping_that_fails_stops_the_test_and_names_the_error(bench: Bench) -> None:
    bench.monkeypatch.setattr(running, "READY_S", 0.5)  # how long the ping is asked again
    unused = f"http://{HOST}:{free_port()}"
    service = bench.start(SCRIMMAGE_CONTROL_URL=unused)

    exit_code, output = bench.test(service.port)
    assert exit_code == 3
    address = re.escape(f"the service cannot reach the control server at {unused}")
    assert re.search(rf"{address} after [0-9.]+ s of asking: .*Connection refused", output)

    exit_code, output = bench.test(service.port, json_out=True)
    assert exit_code == 3
    document, _ = json.JSONDecoder().raw_decode(output)
    assert document["status"] == "infra"
    assert "Connection refused" in document["infra"][0]["message"]
    assert "control_ping" not in document
    sent_nothing(bench)


def test_the_ping_stores_nothing_and_is_signed(
    control_server: ControlServer, tmp_path: Path
) -> None:
    files_before = sorted((tmp_path / "records").rglob("*"))

    refused = (401, {"error": "bad_signature"})
    assert control_server.handle("POST", "/v1/ping", {}, b"") == refused
    forged = protocol.request_headers(TOKEN, "POST", "/v1/ping", b"", time.time())
    assert control_server.handle("POST", "/v1/ping", forged, b"") == refused

    ping = ControlClient(control_server.url, control_server.token).ping()
    assert ping["reached"] is True
    assert ping["runner_id"] == control_server.runner_id

    assert sorted((tmp_path / "records").rglob("*")) == files_before
    assert list(control_server.runs) == [RUN]
    assert control_server.stats.claims_received == 0


def test_a_ping_reply_with_a_bad_signature_is_not_taken() -> None:
    class BadlySigned(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.send_response(200)
            self.send_header(protocol.SIGNATURE, "0" * 64)
            self.end_headers()
            self.wfile.write(b'{"ok": true, "runner_id": "0000000000000000"}')

        def log_message(self, format: str, *args: object) -> None:
            pass

    with HTTPServer((HOST, 0), BadlySigned) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        ping = ControlClient(f"http://{HOST}:{server.server_port}", TOKEN).ping()
    assert ping["reached"] is False
    assert ping["runner_id"] is None
    assert "not signed for this request" in str(ping["detail"])


# An old signed header sent again cannot make the control server read a large body


@pytest.fixture
def bytes_read(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The size of each read the control server makes from a connection."""
    sizes: list[int] = []
    readinto = control._Reader.readinto

    def recorded(reader: control._Reader, buffer: Any) -> int:
        size = readinto(reader, buffer)
        sizes.append(size)
        return size

    monkeypatch.setattr(control._Reader, "readinto", recorded)
    return sizes


def send_large_request(server: ControlServer, seconds_ago: float) -> bytes:
    """Send headers signed at another time with the start of a 14 MB body. Return the reply."""
    signed_at = time.time() - seconds_ago
    signed = protocol.request_headers(server.token, "POST", "/v1/blobs", b"", signed_at)
    lines = ["POST /v1/blobs HTTP/1.1", "Content-Length: 14000000"]
    lines += [f"{name}: {value}" for name, value in signed.items()]
    request = "\r\n".join(lines).encode() + b"\r\n\r\n" + b"x" * 60_000
    reply = b""
    with socket.create_connection((HOST, server.server.server_port), timeout=30) as connection:
        connection.sendall(request)
        with contextlib.suppress(ConnectionResetError):  # the server left the body unread
            while data := connection.recv(4096):
                reply += data
    return reply


def test_a_signed_header_older_than_60_s_is_refused_before_the_body_is_parsed(
    control_server: ControlServer, bytes_read: list[int]
) -> None:
    for seconds_ago in (120, -120):
        reply = send_large_request(control_server, seconds_ago)
        assert reply.startswith(b"HTTP/1.0 401 ")
        assert reply.endswith(b'{"error": "clock"}')
    assert sum(bytes_read) < 60_000

    # A large body with a fresh signature is read in full.
    data = os.urandom(5_000_000)
    blob = {
        "run": RUN,
        "sha256": protocol.digest(data),
        "data": base64.b64encode(data).decode(),
    }
    client = ControlClient(control_server.url, control_server.token)
    assert client.request("POST", "/v1/blobs", blob) == (200, {"ok": True})
    assert sum(bytes_read) > 5_000_000


def test_the_server_takes_at_most_8_kib_off_the_socket_before_it_answers(
    control_server: ControlServer, bytes_read: list[int]
) -> None:
    """Python 3.14 reads 128 KiB ahead by default, so the server sets its own limit."""
    reply = send_large_request(control_server, seconds_ago=120)
    assert reply.startswith(b"HTTP/1.0 401 ")
    assert sum(bytes_read) == 8192
