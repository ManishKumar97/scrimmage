"""The signed messages between the agent's process (the SDK) and the runner's control server."""

import base64
import dataclasses
import hashlib
import http.client
import json
import os
import queue
import signal
import socket
import stat
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from scrimmage import bootstrap, config, protocol, service_client, state
from scrimmage import client as client_module
from scrimmage import control as control_module
from scrimmage import plan as plan_module
from scrimmage.client import WAKE, ControlClient, ControlError, Sender
from scrimmage.control import ControlServer, proc_key
from scrimmage.plan import Plan, no_plan
from scrimmage.records import RecordStore

TOKEN = "a" * 64
RUN_PATH = "/v1/plans/run-1"
THIS_PROCESS = proc_key(None)  # a Sender made without a process name reports its lines under this


@pytest.fixture
def server(tmp_path: Path) -> Iterator[ControlServer]:
    """The runner's control server, with run-1 open."""
    control = ControlServer(TOKEN, RecordStore(tmp_path / "records"))
    control.start()
    control.open_run("run-1", "baseline", {"v": 1})
    yield control
    control.stop()


@pytest.fixture
def client(server: ControlServer) -> ControlClient:
    return ControlClient(server.url, TOKEN)


@pytest.fixture
def offline_client() -> ControlClient:
    """A client whose server does not answer, because nothing listens on this port."""
    return ControlClient("http://127.0.0.1:9", TOKEN)


@pytest.fixture
def fixed_reply_server() -> Iterator[Callable[[bytes, str], str]]:
    """Start a server that gives every request the same reply, and return its address."""
    servers: list[ThreadingHTTPServer] = []

    def start(body: bytes, signature: str) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header(protocol.SIGNATURE, signature)
                self.end_headers()
                self.wfile.write(body)

        fixed = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=fixed.serve_forever, daemon=True).start()
        servers.append(fixed)
        return f"http://127.0.0.1:{fixed.server_address[1]}"

    yield start
    for fixed in servers:
        fixed.shutdown()
        fixed.server_close()


class Sink:
    """Keeps record lines in memory, in place of a Sender."""

    def __init__(self) -> None:
        self.lines: list[dict[str, object]] = []

    def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
        del keep
        self.lines.append(line)
        return True


def signed_headers(path: str = RUN_PATH, stamp: str | None = None) -> dict[str, str]:
    """The headers of a GET request signed with the right token, sent now or at stamp."""
    headers = protocol.request_headers(TOKEN, "GET", path, b"", time.time())
    if stamp is not None:
        headers[protocol.TIME] = stamp
        headers[protocol.SIGNATURE] = protocol.sign_request(
            TOKEN, "GET", path, stamp, headers[protocol.NONCE], b""
        )
    return headers


def line(seq: int, run: str = "run-1") -> dict[str, object]:
    return {
        "v": 1, "run": run, "test": "t", "row": "baseline", "seq": seq,
        "proc": {"host": "h", "pid": 1, "started": "2026-01-01T00:00:00Z"},
        "call": "tool:t", "kind": "tool", "action": "real",
        "args": {"sha256": "0" * 64, "bytes": 2, "preview": "{}"},
        "result": None, "error": None, "start": "2026-01-01T00:00:00Z", "ms": 0,
    }  # fmt: skip


def make_plan(**changes: Any) -> Plan:
    plan = Plan("run-1", "t", "baseline", (), (), (), ("tool:a",), 60.0)
    return dataclasses.replace(plan, **changes)


def plan_with_fault(**fault: object) -> dict[str, object]:
    """A plan as the runner sends it, with one fault written as given."""
    return {**make_plan().to_json(), "faults": [{"call": "tool:a", "when": "always", **fault}]}


# Signed requests and replies


def test_a_signed_request_gets_the_plan_and_the_age_of_the_run(
    server: ControlServer, client: ControlClient
) -> None:
    server.runs["run-1"].opened -= 30.0  # the program took 30 s to load
    status, reply = client.request("GET", RUN_PATH)
    assert status == 200
    assert list(reply) == ["plan"]
    plan = client.fetch_plan("run-1")
    assert isinstance(plan, dict)
    assert 30.0 <= plan.pop("elapsed_s") < 60.0
    assert plan == {"v": 1}
    assert server.runs["run-1"].fetched
    assert server.runs["run-1"].plan == {"v": 1}


def test_a_signed_ping_is_answered_with_the_runner_id(
    server: ControlServer, client: ControlClient
) -> None:
    reply = client.request("POST", "/v1/ping")
    assert reply == (200, {"ok": True, "runner_id": server.runner_id})


def test_a_request_signed_with_another_token_is_refused(server: ControlServer) -> None:
    # The client cannot trust the reply either, as it is signed with the server's token.
    with pytest.raises(ControlError, match="not signed for this request"):
        ControlClient(server.url, "b" * 64).fetch_plan("run-1")

    forged = protocol.request_headers("b" * 64, "GET", RUN_PATH, b"", time.time())
    for_another_run = signed_headers("/v1/plans/run-2")
    no_nonce, no_time, no_signature = signed_headers(), signed_headers(), signed_headers()
    del no_nonce[protocol.NONCE]
    del no_time[protocol.TIME]
    del no_signature[protocol.SIGNATURE]
    for headers in (forged, for_another_run, no_nonce, no_time, no_signature):
        reply = httpx.get(server.url + RUN_PATH, headers=headers)
        assert reply.status_code == 401
        assert reply.json() == {"error": "bad_signature"}


def test_a_request_more_than_a_minute_off_is_refused(server: ControlServer) -> None:
    for seconds in (-120, 120):
        headers = signed_headers(stamp=str(time.time() + seconds))
        reply = httpx.get(server.url + RUN_PATH, headers=headers)
        assert reply.status_code == 401
        assert reply.json() == {"error": "clock"}


@pytest.mark.parametrize("stamp", ["soon", "nan"])
def test_a_time_that_is_not_a_number_is_refused(server: ControlServer, stamp: str) -> None:
    reply = httpx.get(server.url + RUN_PATH, headers=signed_headers(stamp=stamp))
    assert reply.status_code == 401
    assert reply.json() == {"error": "bad_signature"}


def test_a_replayed_request_is_refused(server: ControlServer) -> None:
    headers = signed_headers()
    assert httpx.get(server.url + RUN_PATH, headers=headers).status_code == 200
    replayed = httpx.get(server.url + RUN_PATH, headers=headers)
    assert replayed.status_code == 401
    assert replayed.json() == {"error": "replayed"}


def test_old_nonces_are_forgotten_after_two_minutes() -> None:
    nonces = protocol.NonceStore()
    assert nonces.first_use("n", now=1000.0)
    assert not nonces.first_use("n", now=1000.0 + protocol.NONCE_KEEP_S)
    assert nonces.first_use("n", now=1000.0 + protocol.NONCE_KEEP_S + 1)


def test_a_reply_made_for_another_request_is_refused(
    server: ControlServer, fixed_reply_server: Callable[[bytes, str], str]
) -> None:
    genuine = httpx.get(server.url + RUN_PATH, headers=signed_headers())
    url = fixed_reply_server(genuine.content, genuine.headers[protocol.SIGNATURE])
    with pytest.raises(ControlError, match="not signed for this request"):
        ControlClient(url, TOKEN).fetch_plan("run-1")


def test_a_reply_not_signed_with_the_token_is_refused(
    fixed_reply_server: Callable[[bytes, str], str],
) -> None:
    url = fixed_reply_server(b'{"plan": {"v": 1, "evil": true}}', "f" * 64)
    with pytest.raises(ControlError, match="not signed for this request"):
        ControlClient(url, TOKEN).fetch_plan("run-1")


def test_a_five_minute_clock_gap_stops_at_the_ping_naming_ntp(
    server: ControlServer, client: ControlClient
) -> None:
    server.clock = lambda: time.time() + 300
    ping = client.ping()
    assert ping["reached"] is False
    assert ping["error"] is None
    assert ping["detail"] == "the control server answered 401 clock"
    with pytest.raises(service_client.Setup) as stopped:
        service_client.check_control({"control": ping}, server.runner_id, asked_s=0.0)
    assert stopped.value.code == 3
    assert str(stopped.value) == (
        "the service's clock and this machine's differ by more than 60 s, so every signed "
        "request is refused; set both from the same NTP source"
    )


def test_the_client_never_retries_a_clock_refusal(
    server: ControlServer, client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.clock = lambda: time.time() + 300
    requests: list[str] = []
    handle = server.handle

    def counted(method: str, path: str, *rest: Any) -> tuple[int, dict[str, object]]:
        requests.append(path)
        return handle(method, path, *rest)

    monkeypatch.setattr(server, "handle", counted)
    with pytest.raises(ControlError, match="no plan for run-1: clock"):
        client.fetch_plan("run-1")
    assert requests == [RUN_PATH]


def test_an_unknown_path_or_run_is_refused(client: ControlClient) -> None:
    assert client.request("GET", "/v1/other") == (404, {"error": "not_found"})
    assert client.request("GET", "/v1/plans/run-9") == (404, {"error": "no_such_run"})
    # Not run_closed, which would tell the program that its run has ended.
    never_opened = client.request("POST", "/v1/records", {"run": "run-9", "lines": []})
    assert never_opened == (404, {"error": "no_such_run"})


@pytest.mark.parametrize(
    ("length", "status"), [("-1", 400), ("abc", 400), (str(protocol.MAX_BODY + 1), 413)]
)
def test_a_message_too_large_or_with_a_bad_length_is_refused(
    client: ControlClient, length: str, status: int
) -> None:
    connection = http.client.HTTPConnection(client.host, client.port, timeout=30)
    # No body is sent, so an answer proves that the server did not wait to read one.
    connection.request("POST", "/v1/records", headers={"Content-Length": length})
    assert connection.getresponse().status == status
    connection.close()


def test_an_idle_connection_is_closed(
    client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(control_module, "READ_TIMEOUT_S", 0.5)
    with socket.create_connection((client.host, client.port), timeout=30) as idle:
        assert idle.recv(1) == b""  # waits until the server closes the connection


def test_an_unreachable_or_bad_server_is_a_control_error(offline_client: ControlClient) -> None:
    with pytest.raises(ControlError, match="not http://host:port"):
        ControlClient("ftp://x", TOKEN)
    with pytest.raises(ControlError, match="cannot reach"):
        offline_client.fetch_plan("run-1")


def test_a_client_that_drops_its_connection_prints_no_traceback(
    server: ControlServer, capsys: pytest.CaptureFixture[str]
) -> None:
    for error in (BrokenPipeError(), ConnectionResetError(), ValueError("a real bug")):
        try:
            raise error
        except (ConnectionError, ValueError):
            server.server.handle_error(None, ("127.0.0.1", 1))
    printed = capsys.readouterr().err
    assert "a real bug" in printed
    assert "BrokenPipeError" not in printed
    assert "ConnectionResetError" not in printed


# The plan


def test_a_plan_that_cannot_be_sent_fails_when_the_run_opens(server: ControlServer) -> None:
    with pytest.raises(TypeError):
        server.open_run("run-2", "baseline", {"v": 1, "path": Path("not JSON")})


def test_the_agent_reads_the_same_plan_the_runner_sent() -> None:
    returns_from = config.Mock("tool:a", None, None, returns_from="acme.mocks:invoice_pdf")
    full = make_plan(
        mocks=(
            returns_from,
            dataclasses.replace(returns_from, args={"invoice_id": "INV-7"}, recorded=True),
        ),
        faults=(
            config.Fault("model", "status 429", "first 1", model="m", retry_after=0),
            config.Fault("model", "status 429", "first 1", retry_after=30),
            config.Fault("tool:a", "error", "always", raises="ValueError"),
            config.Fault("http:a.com", "timeout", "always", method="GET", path="/p"),
            config.Fault("tool:a", "replace", "always", text="t", find="f", as_error=True),
            config.Fault("model", "refuse", "always", form="classifier"),
            config.Fault("model", "unknown tool", "always", tool="lookup"),
        ),
        writes=("tool:refund_order", "http:api.acme.com POST"),
        evaluator="tau2.evaluator:evaluate_simulation",
        elapsed_s=45.0,
    )
    for plan in (make_plan(), full):
        assert Plan.from_json(json.loads(json.dumps(plan.to_json()))) == plan


def test_a_plan_with_an_unknown_fault_word_is_refused() -> None:
    """Running another fault in its place would judge the row on a fault nobody asked for."""
    for do in ("melt", "Timeout", "status", "status 200", "slow", "slow 8", "slow 0s", "slow 999s"):
        with pytest.raises(ValueError, match=f"plan fault {do!r} is not a fault this scrimmage"):
            Plan.from_json(plan_with_fault(do=do))
    known = [do for do in config.FAULTS if do not in ("status", "slow")]
    for do in [*known, "status 429", "slow 2s"]:
        assert Plan.from_json(plan_with_fault(do=do)).faults[0].do == do


def test_a_plan_with_an_unknown_schedule_is_refused() -> None:
    for when in ("once", "3", "call 0", "first", "call 2 "):
        with pytest.raises(ValueError, match=f"plan schedule {when!r} is not one"):
            Plan.from_json(plan_with_fault(do="timeout", when=when))
    for when in ("always", "first 2", "requests 1", "call 3"):
        assert Plan.from_json(plan_with_fault(do="timeout", when=when)).faults[0].when == when


def test_a_plan_with_an_unknown_fault_key_is_refused() -> None:
    """Dropping the key would run the fault without it."""
    with pytest.raises(ValueError, match="plan fault key 'jitter' is not one"):
        Plan.from_json(plan_with_fault(do="status 429", jitter=2))


@pytest.mark.parametrize(
    ("do", "retry_after", "problem"),
    [
        ("status 500", 2, 'works only with do = "status 429" or "status 503"'),
        ("status 429", -1, "expected whole seconds from 0"),
        ("status 429", 2.5, "expected whole seconds from 0"),
        ("status 429", True, "expected whole seconds from 0"),
    ],
)
def test_a_plan_with_a_bad_retry_after_is_refused(
    do: str, retry_after: object, problem: str
) -> None:
    with pytest.raises(ValueError, match=f"plan fault retry_after: {problem}"):
        Plan.from_json(plan_with_fault(do=do, retry_after=retry_after))


@pytest.mark.parametrize(
    "mock",
    [
        {"call": "mcp:docs/search"},
        {"call": "http:api.acme.com", "status": 200},
        {"call": "tool:a", "returns": 1},
        {"call": "tool:a", "type": "acme.models:Stock"},
    ],
)
def test_a_plan_with_returns_from_in_the_wrong_mock_is_refused(mock: dict[str, object]) -> None:
    mock = {**mock, "returns_from": "acme.mocks:invoice_pdf"}
    with pytest.raises(ValueError, match="plan mock returns_from: only on a tool mock"):
        Plan.from_json({**make_plan().to_json(), "mocks": [mock]})


def test_every_fault_field_a_plan_carries_is_a_known_plan_key() -> None:
    """A new Fault field fails here until it is added to PLAN_FAULT_KEYS."""
    never_sent = {"expect", "forbid", "pass_rate", "allow_writes"}  # the agent must not see these
    sent = {field.name for field in dataclasses.fields(config.Fault)} - never_sent
    assert sent == plan_module.PLAN_FAULT_KEYS
    values: dict[str, Any] = dict.fromkeys(sent | never_sent, "x")
    assert set(plan_module.fault_json(config.Fault(**values))) == sent


def test_the_time_limit_counts_from_the_start_of_the_run() -> None:
    """A child process fetches its plan late, but its time still counts from the run's start."""
    run = state.RunState(None, Sink(), [], load=lambda: make_plan(elapsed_s=45.0))
    before = time.monotonic()
    run.begin("a", {})  # the first call fetches the plan
    assert before - 45.0 <= run.began <= time.monotonic() - 45.0
    with pytest.raises(ValueError, match="elapsed_s is negative"):
        Plan.from_json({**make_plan().to_json(), "elapsed_s": -1.0})


def test_a_failed_plan_fetch_refuses_the_call_and_is_tried_again_later() -> None:
    answers = [no_plan("run-1", "the server was busy"), make_plan()]
    run = state.RunState(None, Sink(), [], load=lambda: answers.pop(0))
    first = run.begin("a", {})
    assert first.decision.reason == "no_plan"
    assert "the server was busy" in str(run.refusal(first))
    assert run.refused is None
    assert run.begin("a", {}).decision.reason == "no_plan"  # too soon to ask again
    run._try_again_at = 0.0  # pyright: ignore[reportPrivateUsage]
    assert run.begin("a", {}).decision.action == "real"


# Record lines


def test_record_files_and_their_folder_are_owner_only(server: ControlServer) -> None:
    assert stat.S_IMODE(server.store.folder.stat().st_mode) == 0o700
    assert stat.S_IMODE(server.store.path("run-1").stat().st_mode) == 0o600


def test_a_line_sent_twice_is_written_once(server: ControlServer, client: ControlClient) -> None:
    for _ in range(2):
        client.request("POST", "/v1/records", {"run": "run-1", "lines": [line(1)]})
    assert server.store.lines("run-1") == [line(1)]


def test_a_line_of_another_run_is_not_written(server: ControlServer, client: ControlClient) -> None:
    server.open_run("run-2", "baseline", {"v": 1})
    client.request("POST", "/v1/records", {"run": "run-1", "lines": [line(1, run="run-2")]})
    assert server.store.lines("run-1") == []
    assert server.store.lines("run-2") == []


def test_lines_for_a_closed_run_and_its_plan_are_refused(
    server: ControlServer, client: ControlClient
) -> None:
    server.close_run("run-1")
    reply = client.request("POST", "/v1/records", {"run": "run-1", "lines": [line(1)]})
    assert reply == (409, {"error": "run_closed"})
    assert server.store.lines("run-1") == []
    with pytest.raises(ControlError, match="no_such_run"):
        client.fetch_plan("run-1")


def test_a_bad_batch_of_lines_is_refused(server: ControlServer, client: ControlClient) -> None:
    for batch in ({"lines": []}, {"run": "run-1", "lines": [], "made": -1}):
        assert client.request("POST", "/v1/records", batch) == (400, {"error": "bad_batch"})
    # A negative count of dropped lines must not hide the lines that were dropped.
    client.request("POST", "/v1/records", {"run": "run-1", "lines": [], "dropped": -5})
    assert server.runs["run-1"].dropped == 0


def test_the_sender_sends_every_line_and_says_how_many_it_made(
    server: ControlServer, client: ControlClient
) -> None:
    sender = Sender(client, "run-1")
    sender.start()
    for seq in range(1, 1201):
        sender.put(line(seq))
    sender.flush()
    assert len(server.store.lines("run-1")) == 1200
    assert server.runs["run-1"].made == {THIS_PROCESS: 1200}
    assert server.runs["run-1"].dropped == 0


def test_the_runner_is_told_of_a_line_dropped_from_a_full_queue(
    server: ControlServer, client: ControlClient
) -> None:
    sender = Sender(client, "run-1")
    sender.queue.maxsize = 1
    sender.put(line(1))
    sender.put(line(2))
    sender.flush()
    assert server.store.lines("run-1") == [line(1)]
    assert server.runs["run-1"].made == {THIS_PROCESS: 2}
    assert server.runs["run-1"].dropped == 1


def test_a_server_away_for_long_keeps_a_bounded_backlog(
    offline_client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client_module, "QUEUE_SIZE", 3)
    sender = Sender(offline_client, "run-1")
    sender.unsent = [line(seq) for seq in range(1, 6)]
    sender.flush()
    assert len(sender.unsent) == 3
    assert sender.dropped == 2


def test_a_refusal_waits_for_room_instead_of_being_dropped(
    server: ControlServer, client: ControlClient
) -> None:
    sender = Sender(client, "run-1")
    sender.queue.maxsize = 1
    sender.put(line(1))
    refusal = threading.Thread(target=sender.put, args=(line(2),), kwargs={"keep": True})
    refusal.start()
    refusal.join(0.2)
    assert refusal.is_alive()  # the queue is full, so it waits
    sender.start()
    refusal.join(60)
    sender.flush()
    assert server.store.lines("run-1") == [line(1), line(2)]
    assert server.runs["run-1"].dropped == 0


def test_queueing_a_line_never_waits_for_a_batch_in_flight(
    client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sending, release = threading.Event(), threading.Event()
    request = client.request

    def slow_request(*args: Any, **options: Any) -> tuple[int, dict[str, object]]:
        sending.set()
        release.wait(60)
        return request(*args, **options)

    monkeypatch.setattr(client, "request", slow_request)
    sender = Sender(client, "run-1")
    sender.start()
    sender.put(line(1))
    first_batch_started = sending.wait(60)
    second = threading.Thread(target=sender.put, args=(line(2),))
    second.start()
    second.join(30)
    second_waited = second.is_alive()
    release.set()
    sender.flush()
    assert first_batch_started
    assert not second_waited


def test_the_last_lines_go_out_at_once_when_the_program_ends(
    server: ControlServer, client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With a batch window of an hour, only the wake can end the sender's wait in time.
    monkeypatch.setattr(client_module, "BATCH_S", 3600.0)
    monkeypatch.setattr(client_module, "TIMEOUT_S", 0.5)
    sender = Sender(client, "run-1")
    stop_was_set: list[bool] = []
    put_nowait = sender.queue.put_nowait

    def watched_put(item: dict[str, object]) -> None:
        if item is WAKE:
            stop_was_set.append(sender._stop.is_set())  # pyright: ignore[reportPrivateUsage]
        put_nowait(item)

    monkeypatch.setattr(sender.queue, "put_nowait", watched_put)
    sender.start()
    sender.put(line(1))
    sender.flush()
    assert not sender._thread.is_alive()  # pyright: ignore[reportPrivateUsage]
    assert server.store.lines("run-1") == [line(1)]
    assert server.runs["run-1"].made == {THIS_PROCESS: 1}
    # If the wake came first, the thread could start another wait of an hour.
    assert stop_was_set == [True]


def test_the_wake_loses_no_line_and_is_not_sent_as_one(
    server: ControlServer, client: ControlClient, offline_client: ControlClient
) -> None:
    sender = Sender(client, "run-1")
    sender.queue.put(WAKE)
    for seq in range(1, 1201):
        sender.put(line(seq))
    sender.flush()
    assert len(server.store.lines("run-1")) == 1200
    assert server.runs["run-1"].made == {THIS_PROCESS: 1200}

    for eager in (False, True):
        offline = Sender(offline_client, "run-1", eager=eager)
        offline.queue.put(WAKE)
        offline.put(line(1))
        offline.flush()
        assert offline.unsent == [line(1)]


@pytest.mark.parametrize("eager", [False, True])
def test_what_fails_to_send_is_kept_and_sent_again(
    server: ControlServer, client: ControlClient, offline_client: ControlClient, eager: bool
) -> None:
    sender = Sender(offline_client, "run-1", eager=eager)
    sha = hashlib.sha256(b"x").hexdigest()
    assert sender.put_blob(sha, b"x")
    sender.put(line(1))
    sender.flush()
    assert sender.unsent == [line(1)]
    assert len(sender.unsent_posts) == 1

    sender.client = client
    sender.flush()
    assert sender.unsent == []
    assert sender.unsent_posts == []
    assert server.store.lines("run-1") == [line(1)]
    assert server.runs["run-1"].made == {THIS_PROCESS: 1}
    assert (server.store.folder / "blobs" / sha).read_bytes() == b"x"


def test_a_refused_line_tells_the_runner_once(server: ControlServer, client: ControlClient) -> None:
    told: queue.Queue[str] = queue.Queue()
    server.on_refused = lambda run, reason: told.put(run)
    for seq in (1, 2):
        refused = {**line(seq), "action": "refused"}
        client.request("POST", "/v1/records", {"run": "run-1", "lines": [refused]})
    assert told.get(timeout=30) == "run-1"
    with pytest.raises(queue.Empty):
        told.get(timeout=0.2)


# Child processes, which have no sender thread because they may end without exit steps


def test_a_child_sends_each_line_and_cost_as_it_is_made(
    server: ControlServer, client: ControlClient
) -> None:
    child = Sender(client, "run-1", eager=True)
    child.flush()
    assert server.runs["run-1"].made == {}  # a child that made no lines sends nothing

    child.put(line(1))
    assert server.store.lines("run-1") == [line(1)]
    assert server.runs["run-1"].made == {THIS_PROCESS: 1}

    reservation = server.ledger.reserve(1.0)
    assert isinstance(reservation, int)
    child.put_settle(reservation, 0.25)
    assert server.ledger.spent == 0.25
    assert not child._thread.is_alive()  # pyright: ignore[reportPrivateUsage]


def test_a_forked_child_does_not_send_its_parents_lines(
    server: ControlServer, client: ControlClient
) -> None:
    sender = Sender(client, "run-1", "the parent")
    sender.put(line(1))
    sender.forked("the child")
    sender.put(line(2))
    assert server.store.lines("run-1") == [line(2)]
    assert server.runs["run-1"].made == {proc_key("the child"): 1}


# Side-folder items, such as a full model reply


def test_a_side_folder_item_is_stored_by_its_hash_for_its_owner(
    server: ControlServer, client: ControlClient
) -> None:
    data = b"the full model reply"
    sha = hashlib.sha256(data).hexdigest()
    item = {"run": "run-1", "sha256": sha, "data": base64.b64encode(data).decode()}
    for _ in range(2):  # the same item can come twice
        assert client.request("POST", "/v1/blobs", item) == (200, {"ok": True})
    stored = server.store.folder / "blobs" / sha
    assert stored.read_bytes() == data
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    assert stat.S_IMODE(stored.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"sha256": "0" * 64}, "bad_hash"),
        ({"sha256": "not a hash"}, "bad_hash"),
        ({"data": "not base64!"}, "bad_request"),
        ({"run": "run-9"}, "run_closed"),
    ],
)
def test_a_bad_side_folder_item_is_refused(
    client: ControlClient, change: dict[str, str], error: str
) -> None:
    item = {
        "run": "run-1",
        "sha256": hashlib.sha256(b"x").hexdigest(),
        "data": base64.b64encode(b"x").decode(),
        **change,
    }
    _, reply = client.request("POST", "/v1/blobs", item)
    assert reply == {"error": error}


def test_a_full_side_folder_queue_says_so(offline_client: ControlClient) -> None:
    sender = Sender(offline_client, "run-1")
    sender.posts.maxsize = 1
    assert sender.put_blob("a" * 64, b"x") is True
    assert sender.put_blob("b" * 64, b"x") is False


# The budget


def test_no_cost_is_lost_when_the_queue_is_full_or_a_send_fails(
    server: ControlServer, client: ControlClient, offline_client: ControlClient
) -> None:
    sender = Sender(offline_client, "run-1")
    sender.posts.maxsize = 1
    sender.put_blob("a" * 64, b"x")  # the side-folder queue is now full
    for _ in range(200):
        reservation = server.ledger.reserve(0.5)
        assert isinstance(reservation, int)
        sender.put_settle(reservation, 0.25)
    sender.flush()
    assert len(sender.settles) == 200

    sender.client = client
    sender.flush()
    assert not sender.settles
    assert server.ledger.reserved == 0.0
    assert server.ledger.spent == 50.0


# Stopping


def blocked_signals(thread: threading.Thread) -> set[int]:
    """The signals a thread blocks. Linux shows them as a hex mask, where bit 0 is signal 1."""
    status = Path(f"/proc/self/task/{thread.native_id}/status").read_text()
    mask = int(status.split("SigBlk:")[1].split()[0], 16)
    return {number for number in range(1, 65) if mask >> (number - 1) & 1}


@pytest.mark.skipif(not Path("/proc/self/task").is_dir(), reason="reads Linux's /proc")
def test_the_sender_thread_blocks_the_stop_signals_and_its_creator_does_not(
    client: ControlClient,
) -> None:
    """A SIGTERM must go to the main thread, the only one that can run its handler."""
    sender = Sender(client, "run-1")
    before = blocked_signals(threading.current_thread())
    sender.start()
    in_sender = blocked_signals(sender._thread)  # pyright: ignore[reportPrivateUsage]
    after = blocked_signals(threading.current_thread())
    sender.flush()
    assert {signal.SIGINT, signal.SIGTERM} <= in_sender
    assert after == before
    assert signal.SIGTERM not in after


def test_a_call_stopped_and_then_ended_has_one_line() -> None:
    sink = Sink()
    run = state.RunState(make_plan(), sink, [])
    step = run.begin("a", {})
    run.stop_open()
    run.finish(step, result="late")
    assert len(sink.lines) == 1
    assert "ScrimmageStopped" in str(sink.lines[0]["error"])


def test_a_process_that_outlives_its_run_makes_no_more_calls(
    server: ControlServer, client: ControlClient
) -> None:
    sender = Sender(client, "run-1", eager=True)
    run = state.RunState(make_plan(), sender, [])
    sender.on_closed = run.run_closed
    server.close_run("run-1")
    run.finish(run.begin("a", {}))  # the runner refuses this call's line
    assert run.refused == state.CLOSED
    late = run.begin("a", {})
    assert late.decision.reason == "poisoned"
    assert "run has ended" in str(run.refusal(late))


class ProcessEnded(BaseException):
    """Raised in place of the kill that ends the process."""


def test_a_sigterm_inside_the_exit_drain_loses_no_line(
    offline_client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handler runs on the thread that holds the send lock, and the worker it starts to
    send the last lines needs that lock. The drain must end first, then the process."""
    batches: list[dict[str, Any]] = []
    signalled = threading.Event()

    def request(
        method: str, path: str, batch: dict[str, Any], **options: Any
    ) -> tuple[int, dict[str, object]]:
        if not signalled.is_set():
            signalled.set()
            signal.raise_signal(signal.SIGTERM)  # it arrives inside the first send
        batches.append(batch)
        return 200, {}

    def kill(pid: int, signum: int) -> None:
        raise ProcessEnded

    monkeypatch.setattr(offline_client, "request", request)
    monkeypatch.setattr(os, "kill", kill)
    monkeypatch.setattr(bootstrap, "TERM_WAIT_S", 0.2)  # so a stuck worker fails fast
    sender = Sender(offline_client, "run-1")
    for seq in range(1, 701):
        sender.put(line(seq))
    before = signal.getsignal(signal.SIGTERM)
    bootstrap.handle_sigterm(sender.flush, sender)
    try:
        with pytest.raises(ProcessEnded):
            sender.flush()
    finally:
        signal.signal(signal.SIGTERM, before)
    sent = [entry["seq"] for batch in batches for entry in batch["lines"]]
    assert sorted(sent) == list(range(1, 701))
    assert batches[-1]["made"] == 700
