"""The entry gate of a service, in the test process, with a real control server.

A request without the run header must reach the app as if Scrimmage were not there. A request
with it must follow its own run's plan, or get a 503 and never reach the app.
"""

import asyncio
import contextvars
import json
import os
import threading
import time
import types
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx2
import jsonschema
import pytest
import starlette.applications
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

import scrimmage
from scrimmage import asgi_gate, http_gate, protocol, runner, state, tool_gate
from scrimmage.client import CAP, ControlError, RunSender
from scrimmage.config import Mock
from scrimmage.errors import ScrimmageRefused
from service_harness import Reply, Service, drive, eventually
from service_harness import service as make_service
from test_http_gate import Budget
from test_service_units import sink_of
from test_threadctx import a_run, in_thread, try_write

SCHEMAS = Path(scrimmage.__file__).parent / "schemas"
REAL_TOOL_RAN = "a real order lookup must never run in a test"

# What the app was called with, in order. The svc fixture empties both.
seen_scopes: list[dict[str, Any]] = []
seen_contexts: list[contextvars.Context] = []


def real_get_order(order_id: str) -> str:
    raise AssertionError(REAL_TOOL_RAN)


get_order = tool_gate.gate(real_get_order, "get_order")


async def app(scope: Any, receive: Any, send: Any) -> None:
    """Calls the gated tool, then answers with its result and with the request it was sent."""
    seen_scopes.append(scope)
    seen_contexts.append(contextvars.copy_context())
    message = await receive()
    try:
        answer = get_order("1")
    except (AssertionError, ScrimmageRefused) as error:
        answer = str(error)
    headers = [[name.decode(), value.decode()] for name, value in scope["headers"]]
    body = {"answer": answer, "headers": headers, "body": message["body"].decode()}
    await send({"type": "http.response.start", "status": 200, "headers": [(b"x-app", b"1")]})
    await send({"type": "http.response.body", "body": json.dumps(body).encode()})


GATED_APP = asgi_gate.Entry(app)
STARLETTE_APP = Starlette(routes=[Mount("/", app)])


@pytest.fixture
def svc(tmp_path: Path) -> Iterator[Service]:
    seen_scopes.clear()
    seen_contexts.clear()
    yield from make_service(tmp_path / "records")


def mock_order(answer: str) -> tuple[Mock, ...]:
    return (Mock("tool:get_order", answer, None),)


def send(to: Any, *headers: tuple[bytes, bytes], **options: Any) -> Reply:
    return asyncio.run(drive(to, headers=list(headers), **options))


def answer_of(reply: Reply) -> str:
    return json.loads(reply.body)["answer"]


def is_refusal(reply: Reply, code: str) -> bool:
    """Whether the reply is the gate's own 503 with this code, and holds nothing of the app's."""
    body = json.dumps({"error": code}).encode()
    headers = {
        "content-type": "application/json",
        "content-length": str(len(body)),
        "x-scrimmage-error": code,
    }
    return (reply.status, reply.headers, reply.body) == (503, headers, body)


def watch_requests(svc: Service, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The path of every request the service sends to the control server from now on."""
    paths: list[str] = []
    request = svc.client.request

    def watched(method: str, path: str, *args: Any, **options: Any) -> Any:
        paths.append(path)
        return request(method, path, *args, **options)

    monkeypatch.setattr(svc.client, "request", watched)
    return paths


def test_four_parallel_runs_each_see_only_their_plan(svc: Service) -> None:
    # The runner sends a setup request before the runs, under a name of its own.
    names = ["setup-0123456789ab", *[f"run-{i:012x}" for i in range(3)]]
    for name in names:
        svc.open(name, mocks=mock_order(f"order for {name}"))

    async def send_all() -> list[Reply]:
        return await asyncio.gather(
            *[drive(GATED_APP, headers=[svc.header(name)]) for name in names]
        )

    replies = asyncio.run(send_all())
    assert [answer_of(reply) for reply in replies] == [f"order for {name}" for name in names]
    for name in names:
        lines = svc.closed(name)
        assert [line["call"] for line in lines if "call" in line] == ["tool:get_order"]
        assert {line["run"] for line in lines} == {name}


def test_plain_requests_reach_the_app_byte_for_byte(svc: Service) -> None:
    """Runs are served in between, and the server's own context holds a run by mistake."""
    # A client may send names that look like Scrimmage's. Without the run header they mean nothing.
    headers = [(b"x-scrimmage-probe", b"1"), (b"x-scrimmage-time", b"1"), (b"accept", b"*/*")]
    scopes = [
        {"type": "http", "method": "POST", "path": "/chat", "headers": headers, "number": number}
        for number in range(1000)
    ]
    without_scrimmage = asyncio.run(drive(app, scope=dict(scopes[0])))
    assert answer_of(without_scrimmage) == REAL_TOOL_RAN
    seen_scopes.clear()

    names = [svc.open(mocks=mock_order("mocked")) for _ in range(4)]
    leaked = contextvars.copy_context()
    leaked.run(state.SLOT.set, state.Joined("run-leaked", state.RunState(None, None, [])))  # type: ignore[arg-type]

    async def send_all() -> tuple[list[Reply], list[Reply]]:
        first = [drive(GATED_APP, scope=scope) for scope in scopes[:500]]
        runs = [drive(GATED_APP, headers=[svc.header(name)]) for name in names]
        last = [drive(GATED_APP, scope=scope) for scope in scopes[500:]]
        replies = await asyncio.gather(*first, *runs, *last)
        return replies[:500] + replies[504:], replies[500:504]

    plain_replies, run_replies = leaked.run(asyncio.run, send_all())
    assert plain_replies == [without_scrimmage] * 1000
    assert [answer_of(reply) for reply in run_replies] == ["mocked"] * 4
    # The app was given the server's own scope objects, not copies.
    assert {id(scope) for scope in seen_scopes if "number" in scope} == set(map(id, scopes))


def test_the_run_header_never_reaches_the_app(svc: Service) -> None:
    name = svc.open(mocks=mock_order("mocked"))
    _, value = svc.header(name)
    reply = send(
        GATED_APP, (b"X-Scrimmage-Run", value), (b"x-scrimmage-other", b"1"), (b"accept", b"a")
    )
    assert reply.status == 200
    assert json.loads(reply.body)["headers"] == [["accept", "a"]]


def test_a_run_request_whose_plan_cannot_be_claimed_gets_503_and_never_reaches_the_app(
    svc: Service,
) -> None:
    closed = svc.open()
    svc.server.close_run(closed)
    assert is_refusal(send(GATED_APP, svc.header(closed)), "no-such-run")

    # The service may import only from acme.
    other_type = svc.open(mocks=(Mock("tool:get_order", 1, "other.models:Order"),))
    assert is_refusal(send(GATED_APP, svc.header(other_type)), "plan-unavailable")
    other_function = svc.open(
        mocks=(Mock("tool:get_order", None, None, returns_from="other.mocks:make"),)
    )
    assert is_refusal(send(GATED_APP, svc.header(other_function)), "plan-unavailable")

    runner_stopped = svc.open()
    svc.server.stop()
    assert is_refusal(send(GATED_APP, svc.header(runner_stopped)), "plan-unavailable")
    assert seen_scopes == []


def test_a_claim_refused_for_the_clock_gets_503_clock(svc: Service) -> None:
    name = svc.open()
    svc.server.clock = lambda: time.time() + 300
    assert is_refusal(send(GATED_APP, svc.header(name)), "clock")
    assert seen_scopes == []


def test_a_second_claim_of_a_run_gets_503_claimed(svc: Service) -> None:
    name = svc.open(mocks=mock_order("mocked"), grace=30.0)
    assert send(GATED_APP, svc.header(name)).status == 200
    assert is_refusal(send(GATED_APP, svc.header(name)), "claimed")
    assert len(seen_scopes) == 1


@pytest.mark.stub_record_lines
def test_lines_from_a_process_that_did_not_claim_are_refused(svc: Service) -> None:
    name = svc.open()
    claimer = {"host": "h", "pid": 1, "started": "a"}
    other = {"host": "h", "pid": 2, "started": "b"}
    svc.client.claim(name, claimer)
    line = {"v": 1, "run": name, "test": "t", "row": "baseline", "seq": 1}
    for process, expected in ((other, 409), (claimer, 200)):
        batch = {"run": name, "lines": [{**line, "proc": process}]}
        status, reply = svc.client.request("POST", "/v1/records", batch)
        assert status == expected
        assert reply.get("error") == ("not_the_claimer" if process is other else None)
    # The plan of a service run is claimed, never fetched.
    assert svc.client.request("GET", f"/v1/plans/{name}")[0] == 409


def test_a_malformed_or_doubled_run_header_gets_503_with_no_control_request(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = svc.open()
    good = svc.header(name)
    control_requests = watch_requests(svc, monkeypatch)
    assert is_refusal(send(GATED_APP, good, good), "bad-run-header")
    for value in (
        name.encode(),
        good[1] + b"0",
        b"run-NOTHEX0000.0123456789abcdef",
        b"probe-0123456789ab.0123456789abcdef",
    ):
        assert is_refusal(send(GATED_APP, (b"x-scrimmage-run", value)), "bad-run-header")
    assert control_requests == []
    assert seen_scopes == []


def test_a_header_with_a_wrong_mac_gets_503_with_no_control_request(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = svc.open("run-0123456789ab")
    mac = protocol.run_mac(svc.token, name)
    wrong_macs = [
        "0" * 16,
        mac[:15] + ("1" if mac[15] == "0" else "0"),
        protocol.run_mac("another-token-" + "0" * 40, name),
        protocol.run_mac(svc.token, "setup-0123456789ab"),
    ]
    control_requests = watch_requests(svc, monkeypatch)
    for wrong in wrong_macs:
        reply = send(GATED_APP, (b"x-scrimmage-run", f"{name}.{wrong}".encode()))
        assert is_refusal(reply, "bad-run-header")
    assert control_requests == []
    assert seen_scopes == []


def send_probe(svc: Service, *headers: tuple[bytes, bytes], body: bytes = b"") -> Reply:
    """Send a probe as the runner does. It is signed over an empty body, whatever the body is."""
    signed = protocol.request_headers(svc.token, "POST", "/chat", b"", time.time())
    return send(
        GATED_APP,
        (b"x-scrimmage-run", b"probe-0123456789ab"),
        (b"x-scrimmage-probe", b"1"),
        *[(name.lower().encode(), value.encode()) for name, value in signed.items()],
        *headers,
        body=body,
    )


def test_the_probes_report_with_a_notice_matches_its_schema(svc: Service) -> None:
    message = "httpx2 2.99.0 is newer than the versions"
    svc.process.notice("newer_version", "httpx2", message)
    reply = send_probe(svc)
    assert (reply.status, reply.headers["x-scrimmage-probe"]) == (200, "report")
    report = json.loads(reply.body)
    schema = json.loads((SCHEMAS / "startup-report.v2.json").read_text())
    jsonschema.Draft202012Validator(schema).validate(report)
    assert report["notices"] == [
        {"notice": "newer_version", "library": "httpx2", "message": message}
    ]


@pytest.mark.parametrize(
    "header", [(b"content-length", b"5"), (b"transfer-encoding", b"chunked")], ids=["length", "te"]
)
def test_a_probe_that_declares_a_body_goes_to_the_app_unread(
    svc: Service, header: tuple[bytes, bytes]
) -> None:
    reply = send_probe(svc, header, body=b"hello")
    assert reply.headers == {"x-app": "1"}
    assert json.loads(reply.body)["body"] == "hello"


def test_a_plan_for_other_tools_is_refused_and_the_run_ends_at_once(svc: Service) -> None:
    name = svc.open(tools=("acme.tools:get_order", "acme.tools:refund_order"))
    assert is_refusal(send(GATED_APP, svc.header(name)), "plan-unavailable")
    eventually(lambda: (name, "structure") in svc.refused)
    assert svc.server.runs[name].broken
    assert seen_scopes == []


def test_a_claim_never_uses_the_apps_default_executor(svc: Service) -> None:
    name = svc.open(mocks=mock_order("mocked"))
    app_executor = ThreadPoolExecutor(max_workers=1)

    async def send_with_executor() -> Reply:
        asyncio.get_running_loop().set_default_executor(app_executor)
        return await drive(GATED_APP, headers=[svc.header(name)])

    assert asyncio.run(send_with_executor()).status == 200
    assert not app_executor._threads
    claim_threads = [t for t in threading.enumerate() if t.name.startswith("scrimmage-control-")]
    assert len(claim_threads) >= CAP
    assert not any(thread in state.TAGS for thread in claim_threads)  # they belong to no run


def test_a_claim_with_no_free_slot_waits_about_250_ms_then_gets_503(svc: Service) -> None:
    name = svc.open()
    for _ in range(CAP):
        assert svc.client.try_slot()
    ticks: list[float] = []

    async def tick() -> None:
        while True:
            ticks.append(time.monotonic())
            await asyncio.sleep(0.01)

    async def send_while_ticking() -> Reply:
        ticking = asyncio.create_task(tick())
        reply = await drive(GATED_APP, headers=[svc.header(name)])
        ticking.cancel()
        return reply

    began = time.monotonic()
    reply = asyncio.run(send_while_ticking())
    waited = time.monotonic() - began
    for _ in range(CAP):
        svc.client.slots.release()
    assert is_refusal(reply, "plan-unavailable")
    assert 0.2 <= waited < 1.0
    assert len(ticks) >= 10  # the service went on with other work
    busy, _ = svc.client.load_since(0)
    assert busy == 1


def test_the_nonce_store_drops_expired_entries_without_a_full_sweep() -> None:
    """Anyone who can reach the service's port can add to this store."""
    store = protocol.NonceStore()
    for number in range(10_000):
        assert store.first_use(f"old-{number}", now=number / 100)
    assert not store.first_use("old-9999", now=100.0)

    now = 100.0 + protocol.NONCE_KEEP_S
    began = time.perf_counter()
    for number in range(10_000):
        store.first_use(f"new-{number}", now=now)
    assert time.perf_counter() - began < 1.0
    assert len(store._order) == len(store._seen) < 11_000


def test_the_last_batch_counts_control_busy_and_control_p99_ms(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    calm = svc.open(mocks=mock_order("mocked"))
    assert send(GATED_APP, svc.header(calm)).status == 200
    svc.closed(calm)
    assert svc.server.runs[calm].control_busy == 0
    assert svc.server.runs[calm].control_p99_ms is not None

    names = [svc.open(mocks=mock_order("mocked")) for _ in range(CAP + 1)]
    claim_arrived, answer_claims = threading.Semaphore(0), threading.Event()
    handle = svc.server.handle

    def slow_handle(*args: Any) -> Any:
        claim_arrived.release()
        answer_claims.wait(30)
        return handle(*args)

    monkeypatch.setattr(svc.server, "handle", slow_handle)

    async def send_all() -> tuple[list[Reply], Reply]:
        tasks = [
            asyncio.create_task(drive(GATED_APP, headers=[svc.header(name)]))
            for name in names[:CAP]
        ]
        try:
            for _ in tasks:
                assert await asyncio.to_thread(claim_arrived.acquire, timeout=30)
            # Every slot is held now, so this claim waits for 250 ms and is turned away.
            turned_away = await drive(GATED_APP, headers=[svc.header(names[CAP])])
        finally:
            answer_claims.set()
        return await asyncio.gather(*tasks), turned_away

    replies, turned_away = asyncio.run(send_all())
    assert [reply.status for reply in replies] == [200] * CAP
    assert is_refusal(turned_away, "plan-unavailable")
    for name in names[:CAP]:
        svc.closed(name)
        busy_run = svc.server.runs[name]
        assert busy_run.control_busy == 1
        assert (busy_run.control_p99_ms or 0) >= asgi_gate.CLAIM_WAIT_S * 1000


def test_a_call_in_the_grace_window_is_in_the_record_and_one_after_is_refused(
    svc: Service,
) -> None:
    name = svc.open(mocks=mock_order("mocked"), grace=1.0)
    assert send(GATED_APP, svc.header(name)).status == 200
    [context] = seen_contexts
    time.sleep(0.3)  # a record that closes at the reply would be closed by now
    assert context.run(get_order, "2") == "mocked"
    calls = [line for line in svc.closed(name) if line.get("call") == "tool:get_order"]
    assert len(calls) == 2
    with pytest.raises(ScrimmageRefused, match="has ended"):
        context.run(get_order, "3")


def test_a_call_made_while_the_last_batch_is_sent_is_refused(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = svc.open(mocks=mock_order("mocked"))
    refusals: list[str] = []
    close = RunSender.close

    def call_then_close(sender: RunSender) -> None:
        try:
            seen_contexts[0].run(get_order, "late")
        except ScrimmageRefused as refusal:
            refusals.append(str(refusal))
        close(sender)

    monkeypatch.setattr(RunSender, "close", call_then_close)
    assert send(GATED_APP, svc.header(name)).status == 200
    calls = [line for line in svc.closed(name) if line.get("call") == "tool:get_order"]
    assert len(refusals) == 1
    assert "has ended" in refusals[0]
    assert [call["action"] for call in calls] == ["mock", "refused"]


def test_a_write_from_a_runs_thread_that_lost_its_context_is_refused_and_recorded(
    svc: Service,
) -> None:
    name = svc.open(mocks=mock_order("mocked"), grace=0.3)
    results: list[object] = []

    async def loses_context(scope: Any, receive: Any, send: Any) -> None:
        results.append(in_thread(lambda: contextvars.Context().run(try_write)))
        await app(scope, receive, send)

    assert send(asgi_gate.Entry(loses_context), svc.header(name)).status == 200
    lines = svc.closed(name)
    assert "outside that run's context" in str(results[0])
    assert [line["reason"] for line in lines if line.get("action") == "refused"] == ["orphan"]
    assert runner.context_lost(lines)  # the run is an infrastructure error


def test_both_gates_present_handle_a_request_once(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    asgi_gate.patch_starlette(starlette.applications, svc.process)
    name = svc.open(mocks=mock_order("mocked"))
    control_requests = watch_requests(svc, monkeypatch)
    reply = send(asgi_gate.Entry(STARLETTE_APP), svc.header(name))
    assert answer_of(reply) == "mocked"
    assert control_requests.count("/v1/claims") == 1


def test_starlette_gate_alone_under_testclient(svc: Service) -> None:
    asgi_gate.patch_starlette(starlette.applications, svc.process)
    http_gate.patch(httpx2, http_gate.Context(svc.process, Budget(), None, svc.process.stop))
    name = svc.open(mocks=mock_order("mocked"))
    header, value = svc.header(name)
    with TestClient(STARLETTE_APP) as client:
        in_run = client.post("/chat", headers={header.decode(): value.decode()}).json()
        eventually(lambda: not svc.process.open_runs())
        with_no_run_open = client.post("/chat").json()
        open_run = a_run(svc.process, "run-0123456789ab")
        while_a_run_is_open = client.post("/chat").json()
    assert in_run["answer"] == "mocked"
    assert not any(name.startswith("x-scrimmage") for name, _ in in_run["headers"])
    assert with_no_run_open["answer"] == REAL_TOOL_RAN
    # The test client is code in this process, so the app's write counts as that code's.
    assert "outside any request" in while_a_run_is_open["answer"]
    [line] = sink_of(open_run).lines
    assert (line["call"], line["reason"]) == ("tool:get_order", "orphan")


def test_only_a_process_that_serves_the_app_pops_the_token_path_and_says_it_is_active(
    svc: Service, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", "/run/token")
    # A supervisor of workers imports starlette too, but never serves.
    asgi_gate.active("starlette")
    asgi_gate.patch_starlette(starlette.applications, svc.process)
    assert os.environ["SCRIMMAGE_TOKEN_FILE"] == "/run/token"
    assert "active in service mode" not in capsys.readouterr().err

    with TestClient(STARLETTE_APP) as client:
        for _ in range(2):
            assert client.get("/").status_code == 200
    assert "SCRIMMAGE_TOKEN_FILE" not in os.environ
    assert capsys.readouterr().err.count("active in service mode") == 1


def test_uvicorn_loading_the_app_pops_the_token_path_and_says_it_is_active(
    svc: Service, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Config:
        """The parts of uvicorn's Config that the gate reads."""

        http = "auto"
        http2 = False

        def load(self) -> None:
            self.loaded_app = app

    asgi_gate.patch_uvicorn(types.SimpleNamespace(Config=Config), svc.process)  # type: ignore[arg-type]
    monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", "/run/token")
    config = Config()
    config.load()
    assert isinstance(config.loaded_app, asgi_gate.Entry)
    assert "SCRIMMAGE_TOKEN_FILE" not in os.environ
    assert capsys.readouterr().err.count("active in service mode") == 1


def test_closes_waiting_for_every_slot_never_hold_up_the_claims_that_hold_them(
    svc: Service,
) -> None:
    closing = [svc.open() for _ in range(CAP)]
    claiming = [svc.open() for _ in range(CAP)]
    for name in closing:
        svc.client.claim(name, {"pid": 1})
    close_started, slots_taken = threading.Semaphore(0), threading.Event()

    def close(name: str) -> None:
        close_started.release()
        slots_taken.wait(10)
        sender = RunSender(svc.client, name, {"pid": 1})
        sender.plan_of = lambda: {"run": name}
        sender.close()  # waits for a slot

    for name in closing:
        svc.pool.timers.later(0, lambda name=name: close(name))
    for _ in closing:
        assert close_started.acquire(timeout=10)
    for _ in claiming:
        assert svc.client.try_slot()
    slots_taken.set()
    claims = [
        svc.pool.submit(lambda name=name: svc.client.run_held(lambda: svc.client.claim(name, {})))
        for name in claiming
    ]
    for claim in claims:
        claim.result(10)
    eventually(lambda: all(svc.server.runs[name].made for name in closing))


def test_a_claim_thread_that_asks_for_a_slot_it_does_not_hold_fails_at_once(
    svc: Service,
) -> None:
    claim = svc.pool.submit(lambda: svc.client.claim(svc.open(), {}))
    with pytest.raises(ControlError, match="did not hold"):
        claim.result(10)


def test_a_budget_release_on_a_claim_thread_is_sent_from_a_thread_that_may_wait(
    svc: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, object]] = []

    def request(method: str, path: str, payload: object) -> None:
        sent.append((threading.current_thread().name, payload))

    monkeypatch.setattr(svc.client, "request", request)
    svc.pool.submit(lambda: svc.client.release(7)).result(10)
    eventually(lambda: sent)
    [(thread_name, payload)] = sent
    assert payload == {"ticket": 7}
    assert not thread_name.startswith("scrimmage-control")


def test_a_websocket_with_the_run_header_is_closed(svc: Service) -> None:
    reply = send(GATED_APP, svc.header(svc.open()), scope_type="websocket")
    assert reply.messages == [{"type": "websocket.close", "code": 1008}]
    assert seen_scopes == []


def test_a_forked_worker_such_as_gunicorns_stops_at_its_first_serve(svc: Service) -> None:
    svc.gate.proc = {**svc.gate.proc, "pid": os.getpid() + 1}  # a fork keeps its parent's pid here
    asgi_gate.serving()
    [message] = svc.stopped
    assert "a fork of the one Scrimmage started in" in message


def test_an_app_in_this_process_runs_as_its_caller_and_only_exact_transports_are_in_process(
    svc: Service,
) -> None:
    http_gate.patch(httpx2, http_gate.Context(svc.process, Budget(), None, svc.process.stop))
    run = a_run(svc.process, "run-0123456789ab")
    outside = contextvars.Context()
    in_run = contextvars.copy_context()
    in_run.run(state.SLOT.set, state.Joined(run.name, run))

    class OtherTransport(httpx2.ASGITransport):
        """A subclass could send the request anywhere."""

    async def post(transport: httpx2.ASGITransport) -> str:
        async with httpx2.AsyncClient(transport=transport) as client:
            return (await client.post("http://app.test/orders")).text

    # The request to the app is no web write, but the tool the app calls is a write.
    text = outside.run(asyncio.run, post(httpx2.ASGITransport(GATED_APP)))
    assert "tool:get_order was made outside any request" in text
    with pytest.raises(ScrimmageRefused, match="outside any request"):
        outside.run(asyncio.run, post(OtherTransport(GATED_APP)))
    assert sink_of(run).values("call") == ["tool:get_order", "http:app.test"]
    # A run's own request to the app follows the plan, as any web write does.
    with pytest.raises(ScrimmageRefused, match=r"http:app\.test"):
        in_run.run(asyncio.run, post(httpx2.ASGITransport(GATED_APP)))
    assert len(seen_scopes) == 1


def test_a_hand_made_call_to_the_app_runs_as_its_caller_where_uvicorns_gate_is(
    svc: Service,
) -> None:
    """With uvicorn's gate, a request that Starlette gets first was made by code in this process."""
    asgi_gate.patch_starlette(starlette.applications, svc.process)
    asgi_gate.active("asgi")  # as uvicorn's gate does
    run = a_run(svc.process, "run-0123456789ab")
    reply = contextvars.Context().run(send, STARLETTE_APP)
    assert "outside any request" in answer_of(reply)
    assert sink_of(run).values("call") == ["tool:get_order"]


def test_a_slow_claim_counts_in_the_runs_age(svc: Service, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without it, a run could wait past the runner's own time limit."""
    name = svc.open()
    claim = svc.client.claim

    def slow_claim(*args: Any) -> object:
        plan = claim(*args)
        time.sleep(0.5)
        return plan

    monkeypatch.setattr(svc.client, "claim", slow_claim)
    before = time.monotonic()
    assert send(GATED_APP, svc.header(name)).status == 200
    run = seen_contexts[0].run(state.current)
    assert run is not None
    assert run.began <= before + 0.2
