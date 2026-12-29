"""A service under load, with several workers, many requests at once, or a flood of forged headers.

Most tests here start real uvicorn processes. The lab and bench fixtures stop them.
"""

import http.client
import json
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from conftest import ACME
from fakes.openai_server import FakeOpenAI
from scrimmage import asgi_gate, protocol
from scrimmage.client import ControlClient
from scrimmage.config import Mock
from scrimmage.control import ControlServer
from scrimmage.records import RecordStore
from service_harness import eventually
from test_service import Bench, Lab, bench, lab

pytestmark = pytest.mark.slow
__all__ = ["bench", "lab"]  # the fixtures, used by name

WORKERS = 4
# Written out here, so a change to either limit in the product fails a test.
MOST_CONNECTIONS = 64  # to the control server
MOST_CONTROL_REQUESTS = 8  # from one process
QUESTION = {"message": "Where is order 1234?"}
MOCKS = (
    Mock("tool:get_order", "shipped, Oct 30", None),
    Mock("tool:get_stock", {"sku": "SKU-42", "count": 12}, "acme.models:Stock"),
)
# The openai client runs uname to name its machine.
REAL = ("tool:check_inventory", "process:uname")


@pytest.fixture
def model_url() -> Iterator[str]:
    """The address of a fake model server on this machine."""
    fake = FakeOpenAI(ACME)
    fake.start()
    yield fake.base_url
    fake.stop()


def test_runs_reach_four_worker_pids_and_every_record_matches_its_plan(
    lab: Lab, tmp_path: Path, model_url: str
) -> None:
    """The app holds its worker until this test lets it go, so each run reaches a free one."""
    held: list[socket.socket] = []
    with socket.socket(socket.AF_UNIX) as listener, ThreadPoolExecutor(WORKERS) as pool:
        listener.bind(str(tmp_path / "hold.sock"))
        listener.listen()
        listener.settimeout(60)
        service = lab.start(
            workers=WORKERS,
            HOLD_SOCKET=str(tmp_path / "hold.sock"),
            OPENAI_BASE_URL=model_url,
            OPENAI_API_KEY="test",
        )
        replies = []
        pid_of_run: dict[str, int] = {}
        try:
            for _ in range(WORKERS):
                name, headers = lab.open(mocks=MOCKS, real=REAL)
                replies.append(pool.submit(service.post, "/chat-held", QUESTION, headers))
                connection, _ = listener.accept()
                held.append(connection)
                pid_of_run[name] = int(connection.makefile().readline())
        finally:
            for connection in held:
                connection.close()  # lets the worker go
        statuses = [reply.result(60)[0] for reply in replies]

    assert statuses == [200] * WORKERS, service.text
    assert len(set(pid_of_run.values())) == WORKERS
    assert set(pid_of_run.values()) == set(service.workers())
    for name, pid in pid_of_run.items():
        lines = lab.lines(name)
        assert {(line["run"], line["row"], line["proc"]["pid"]) for line in lines} == {
            (name, "baseline", pid)
        }


def test_scrimmage_test_with_four_parallel_runs_on_four_workers_keeps_each_record_whole(
    bench: Bench,
) -> None:
    service = bench.start(workers=WORKERS)
    code, output = bench.test(service.port, runs=4, parallel=4)
    assert code == 0, output
    names = list(bench.summaries())
    assert sum(name.startswith("run-") for name in names) == 4
    workers = set(service.workers())
    assert len(workers) == WORKERS
    for name in names:
        lines = bench.lines(name)
        assert {(line["run"], line["test"]) for line in lines} == {(name, "order-status")}
        from_workers = [line for line in lines if line.get("proc", {}).get("pid") in workers]
        assert {line["row"] for line in from_workers} == {"baseline"}


def test_a_sixty_fifth_control_connection_waits_and_is_served(tmp_path: Path) -> None:
    token = secrets.token_hex(32)
    control = ControlServer(token, RecordStore(tmp_path / "records"))
    control.start()
    client = ControlClient(control.url, token)
    held: list[socket.socket] = []
    try:
        control.open_run("run-1", "baseline", {"run": "run-1"}, service=True)
        for _ in range(MOST_CONNECTIONS):
            held.append(socket.create_connection((client.host, client.port)))
            held[-1].sendall(b"POST /v1/claims HTTP/1.1\r\n")  # the rest never comes
        eventually(lambda: control.server.slots._value == 0)  # type: ignore[attr-defined]
        with ThreadPoolExecutor(1) as pool:
            claim = pool.submit(client.claim, "run-1", {"pid": 1})
            time.sleep(0.5)
            assert not claim.done()
            held.pop().close()
            plan = claim.result(10)
        assert isinstance(plan, dict)
        assert plan["run"] == "run-1"
    finally:
        for connection in held:
            connection.close()
        control.stop()


def test_each_process_sends_at_most_eight_control_requests_at_once(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = lab.start()
    in_flight, most, lock = 0, 0, threading.Lock()
    answer_claims = threading.Event()
    handle = lab.server.handle

    def slow_handle(method: str, path: str, *args: Any) -> Any:
        nonlocal in_flight, most
        with lock:
            in_flight += 1
            most = max(most, in_flight)
        try:
            if path == "/v1/claims":
                answer_claims.wait(30)
            return handle(method, path, *args)
        finally:
            with lock:
                in_flight -= 1

    monkeypatch.setattr(lab.server, "handle", slow_handle)
    refused = 2 * MOST_CONTROL_REQUESTS
    runs = [lab.open() for _ in range(MOST_CONTROL_REQUESTS + refused)]
    with ThreadPoolExecutor(len(runs)) as pool:
        replies = [pool.submit(service.post, "/echo", None, headers) for _, headers in runs]
        try:
            eventually(lambda: sum(reply.done() for reply in replies) == refused, within=30)
            assert in_flight == MOST_CONTROL_REQUESTS
        finally:
            answer_claims.set()
        statuses = [reply.result(30)[0] for reply in replies]
    assert most == MOST_CONTROL_REQUESTS
    assert sorted(statuses) == [200] * MOST_CONTROL_REQUESTS + [503] * refused


def send_forged_headers(port: int, stop: threading.Event) -> list[int]:
    """Send requests with a MAC made without the token until stopped, and return the statuses."""
    statuses: list[int] = []
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    while not stop.wait(0.01):
        forged = f"run-{secrets.token_hex(6)}.{secrets.token_hex(8)}"
        connection.request("POST", "/echo", headers={"x-scrimmage-run": forged})
        reply = connection.getresponse()
        reply.read()
        statuses.append(reply.status)
    connection.close()
    return statuses


def test_a_header_flood_turns_runs_into_nothing_worse_than_infrastructure_errors(
    lab: Lab, model_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_named: list[str] = []  # the run each control request is about
    handle = lab.server.handle

    def watched_handle(method: str, path: str, headers: Any, body: bytes) -> Any:
        runs_named.append(json.loads(body)["run"])
        return handle(method, path, headers, body)

    monkeypatch.setattr(lab.server, "handle", watched_handle)
    service = lab.start(OPENAI_BASE_URL=model_url, OPENAI_API_KEY="test")
    stop = threading.Event()
    with ThreadPoolExecutor(8) as flood, ThreadPoolExecutor(4) as pool:
        senders = [flood.submit(send_forged_headers, service.port, stop) for _ in range(8)]
        try:
            time.sleep(1)
            assert runs_named == []
            runs = dict(lab.open(mocks=MOCKS, real=REAL) for _ in range(4))
            sent = [pool.submit(service.post, "/chat", QUESTION, runs[name]) for name in runs]
            replies = [reply.result(60) for reply in sent]
        finally:
            stop.set()
    forged_statuses = [status for sender in senders for status in sender.result()]
    assert len(forged_statuses) > 100
    assert set(forged_statuses) == {503}
    for status, reply in replies:
        assert status == 200
        assert "Oct 30" in reply["reply"]
    assert all(lab.lines(name) for name in runs)
    assert set(runs_named) == set(runs)


def test_the_mac_check_costs_microseconds() -> None:
    token = secrets.token_hex(32)
    gate = cast(asgi_gate.Gate, SimpleNamespace(token=token))
    name = "run-0123456789ab"
    header = f"{name}.{protocol.run_mac(token, name)}".encode()
    rounds = 20_000
    began = time.perf_counter()
    for _ in range(rounds):
        assert asgi_gate.checked_name(gate, [header]) == name
    assert (time.perf_counter() - began) / rounds < 50e-6
