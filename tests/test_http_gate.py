"""The httpx2 gate in one process, with lines kept in a list and a mock transport."""

import asyncio
import dataclasses
import gzip
import json
import threading
import time
import tomllib
import types
import zlib
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import httpx2
import jsonschema
import openai
import pytest

from scrimmage import http_gate, state
from scrimmage import plan as plan_module
from scrimmage.budget import ASK_MAX_S, Held, Ledger, Shortfall, too_big_text
from scrimmage.client import ControlClient
from scrimmage.config import Fault, Mock, ModelHost
from scrimmage.decide import Call, Counters
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from scrimmage.provider_openai import Rates
from scrimmage.providers.base import Fields
from scrimmage.providers.impl.openai import OpenAI
from scrimmage.runner import STOP_TEST, real_error

URL = "https://api.openai.com/v1/chat/completions"
BODY = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}
REPLY = {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


class Sink:
    def __init__(self) -> None:
        self.lines: list[dict[str, object]] = []
        self.blobs: dict[str, bytes] = {}
        self.settles: list[tuple[int, float]] = []
        self.notices: list[dict[str, object]] = []

    def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
        if line.get("notice") == "newer_version":
            self.notices.append(line)  # a release past the tested range adds it; kept apart so
            return True  # it does not shift the lines a test reads by position
        self.lines.append(line)
        return True

    def put_blob(self, sha: str, data: bytes) -> bool:
        self.blobs[sha] = data
        return True

    def put_settle(self, reservation: int, usd: float) -> None:
        self.settles.append((reservation, usd))


class Budget:
    """Stands in for the runner: records reservations, optionally slowly."""

    def __init__(self, limit: float | None = None, delay: float = 0.0) -> None:
        self.ledger = Ledger(limit)
        self.delay = delay

    def reserve(
        self,
        run: str,
        usd: float,
        label: str = "",
        ticket: int | None = None,
        under_held: bool = False,
    ) -> int | Shortfall:
        time.sleep(self.delay)
        return self.ledger.reserve(usd, run, label, ticket, under_held)

    def release(self, ticket: int) -> None:
        self.ledger.release(ticket)


def make_plan(
    faults: tuple[Fault, ...] = (),
    budget: float | None = None,
    time_limit_s: float = 60.0,
    **kw: Any,
) -> Plan:
    return Plan(
        "run-1", "t", "row", (), faults, (), (), time_limit_s, budget_usd=budget,
        **{"model_hosts": (ModelHost("gateway.acme.internal", "openai"),), **kw},
    )  # fmt: skip


@pytest.fixture
def gated() -> Iterator[None]:
    yield
    state.install(None)


def stopper(stops: list[str]) -> Any:
    return stops.append


def install(plan: Plan, client: Any = None) -> tuple[Sink, http_gate.Context]:
    sink = Sink()
    run = state.RunState(plan, sink, [])
    state.install(run)
    ctx = http_gate.Context(run, client or Budget(), sink, stopper([]))
    http_gate.patch(httpx2, ctx)
    return sink, ctx


def answer(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json=REPLY)


def client() -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(answer))


def test_without_a_run_the_gate_passes_the_request_through(gated: None) -> None:
    sink, _ = install(make_plan())
    state.install(None)
    assert client().post(URL, json=BODY).status_code == 200
    assert sink.lines == []
    assert sink.notices == []  # the locked httpx2 is inside the tested range


@pytest.mark.design("gate.other_hosts_gated")
def test_a_write_to_a_host_that_is_not_a_model_host_is_refused(gated: None) -> None:
    sink, _ = install(make_plan())
    with pytest.raises(ScrimmageRefused, match="POST /refunds"):
        client().post("https://orders.acme.internal/refunds", json={})
    assert sink.lines[0]["call"] == "http:orders.acme.internal"
    assert sink.lines[0]["reason"] == "web_write"


def test_a_refused_request_keeps_nothing_of_the_body_it_was_given(gated: None) -> None:
    """The refusal's error must not sit in a reference cycle with the frames it crossed: a
    body that is a view into a BytesIO lives as long as those frames, and where a cycle holds
    them the BytesIO cannot close until the collector runs, then reports an unraisable
    BufferError in whichever test is running."""
    import gc
    import io

    install(make_plan())
    gc.collect()
    gc.disable()
    try:
        buffer = io.BytesIO(b"{}")
        try:  # not pytest.raises, whose own record of the error may be a cycle
            client().post(
                "https://orders.acme.internal/refunds", content=cast(Any, buffer.getbuffer())
            )
        except ScrimmageRefused:
            pass
        else:
            pytest.fail("the request was not refused")
        buffer.close()  # raises BufferError while a view of it is still held
    finally:
        gc.enable()


@pytest.mark.design("gate.model_hosts_setting")
def test_a_team_gateway_under_model_hosts_is_a_model_call(gated: None) -> None:
    sink, _ = install(make_plan())
    client().post("https://gateway.acme.internal/v1/chat/completions", json=BODY)
    assert sink.lines[0]["call"] == "model:openai"


def test_a_read_on_a_model_host_runs_and_is_recorded(gated: None) -> None:
    sink, _ = install(make_plan())
    assert client().get("https://api.openai.com/v1/files").status_code == 200
    line = sink.lines[0]
    assert (line["call"], line["action"], line["method"]) == ("http:api.openai.com", "real", "GET")


@pytest.mark.design("gate.reply_unchanged")
def test_the_agent_gets_the_reply_exactly_as_it_was_sent(gated: None) -> None:
    sink, _ = install(make_plan())
    response = client().post(URL, json=BODY)
    assert response.json() == REPLY
    line = sink.lines[0]
    assert line["tokens"] == {"input": 10, "output": 5, "cached": 0} and line["status"] == 200
    assert line["cost_estimated"] is False


@pytest.mark.design("gate.handled_once")
def test_a_request_is_decided_once(gated: None) -> None:
    sink, ctx = install(make_plan())
    http_gate.patch(httpx2, ctx)  # a second patch does not wrap twice
    client().post(URL, json=BODY)
    assert len(sink.lines) == 1


@pytest.mark.design("gate.async_same_path")
def test_the_async_gate_follows_the_same_path(gated: None) -> None:
    faults = (Fault("model", "status 429", "first 1"),)
    sink, _ = install(make_plan(faults))

    async def go() -> list[int]:
        transport = httpx2.MockTransport(answer)
        async with httpx2.AsyncClient(transport=transport) as c:
            first = await c.post(URL, json=BODY)
            second = await c.post(URL, json=BODY)
            return [first.status_code, second.status_code]

    assert asyncio.run(go()) == [429, 200]
    assert [x["action"] for x in sink.lines] == ["fault", "real"]


@pytest.mark.design("gate.async_no_block")
def test_an_async_call_does_not_block_the_loop_while_it_reserves(gated: None) -> None:
    ticked = threading.Event()
    waited: list[bool] = []

    class Waits(Budget):
        """The reserve ends only once a task on the loop has ticked ten times. Had it run on
        the loop's thread, the ticker could not run, and the wait would reach its ceiling."""

        def reserve(
            self,
            run: str,
            usd: float,
            label: str = "",
            ticket: int | None = None,
            under_held: bool = False,
        ) -> int | Shortfall:
            waited.append(ticked.wait(30))
            return super().reserve(run, usd, label, ticket, under_held)

    install(make_plan(budget=100.0), Waits(limit=100.0))

    async def ticker() -> None:
        for _ in range(10):
            await asyncio.sleep(0.01)
        ticked.set()

    async def go() -> None:
        tick = asyncio.create_task(ticker())
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as c:
            await c.post(URL, json=BODY)
        await tick

    asyncio.run(go())
    assert waited == [True]  # the loop kept running while the call reserved


def test_a_timeout_fault_on_the_async_path_is_httpx2s_own(gated: None) -> None:
    install(make_plan((Fault("model", "timeout", "always"),)))

    async def go() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as c:
            await c.post(URL, json=BODY)

    with pytest.raises(httpx2.ReadTimeout):
        asyncio.run(go())


@pytest.mark.design("budget.cancelled_reservation_given_back")
def test_a_task_cancelled_while_it_reserves_gives_the_reservation_back(gated: None) -> None:
    entered, release = threading.Event(), threading.Event()

    class Held(Budget):
        def reserve(
            self,
            run: str,
            usd: float,
            label: str = "",
            ticket: int | None = None,
            under_held: bool = False,
        ) -> int | Shortfall:
            entered.set()
            release.wait(60)
            return super().reserve(run, usd, label, ticket, under_held)

    sink, _ = install(make_plan(budget=100.0), Held(limit=100.0))

    async def go() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as c:
            task = asyncio.create_task(c.post(URL, json=BODY))
            await until_set(entered)  # it is now waiting for the reservation
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            release.set()  # the thread gets its reservation with nobody to use it

    async def within_seconds() -> None:
        # A gate left on by an earlier test would never reach Held.reserve, and this wait
        # would sit in a test slot. It fails here instead.
        try:
            await asyncio.wait_for(go(), 5)
        finally:
            release.set()  # a held thread must not outlive a failure

    asyncio.run(within_seconds())  # it waits for the thread, which gives the reservation back
    assert sink.settles == [(1, 0.0)]
    assert [str(x["error"]).split(":")[0] for x in sink.lines] == ["CancelledError"]
    assert real_error(sink.lines[0]) is None  # cancelling is not the provider failing


@pytest.mark.design("budget.cancelled_reservation_given_back")
def test_a_task_cancelled_just_after_it_reserved_gives_the_reservation_back(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def done_then_cancelled(work: Any) -> None:
        work()  # the thread finished, and the cancel lands before the task wakes
        raise asyncio.CancelledError

    budget = Budget(limit=100.0)
    sink, _ = install(make_plan(budget=100.0), budget)
    monkeypatch.setattr(asyncio, "to_thread", done_then_cancelled)

    async def go() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as c:
            with pytest.raises(asyncio.CancelledError):
                await c.post(URL, json=BODY)

    asyncio.run(go())
    assert sink.settles == [(1, 0.0)]
    assert [str(x["error"]).split(":")[0] for x in sink.lines] == ["CancelledError"]


@pytest.mark.design("budget.cancelled_in_the_queue_is_recorded")
def test_work_that_starts_after_the_cancel_does_nothing(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    late: list[Any] = []

    async def cancelled_first(work: Any) -> None:
        late.append(work)  # a thread picked it up, and the cancel got to the lock first
        raise asyncio.CancelledError

    budget = Budget(limit=100.0)
    sink, _ = install(make_plan(budget=100.0), budget)
    monkeypatch.setattr(asyncio, "to_thread", cancelled_first)

    async def go() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as c:
            with pytest.raises(asyncio.CancelledError):
                await c.post(URL, json=BODY)

    asyncio.run(go())
    assert isinstance(late[0](), http_gate.Pause)  # it asked nothing
    assert len(sink.lines) == 1 and sink.settles == []
    assert budget.ledger.reserved == 0.0


@pytest.mark.design("budget.cancelled_in_the_queue_is_recorded")
def test_tasks_cancelled_before_a_thread_took_them_keep_their_lines(gated: None) -> None:
    entered, release = threading.Event(), threading.Event()

    class Held(Budget):
        def reserve(
            self,
            run: str,
            usd: float,
            label: str = "",
            ticket: int | None = None,
            under_held: bool = False,
        ) -> int | Shortfall:
            entered.set()
            release.wait(60)
            return super().reserve(run, usd, label, ticket, under_held)

    sink, _ = install(make_plan(budget=100.0), Held(limit=100.0))

    async def go() -> None:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as c:
            tasks = [asyncio.create_task(c.post(URL, json=BODY)) for _ in range(5)]
            await until_set(entered)  # one holds the only thread, four wait for it
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            release.set()
            await asyncio.sleep(0.1)

    asyncio.run(go())
    assert [str(x["error"]).split(":")[0] for x in sink.lines] == ["CancelledError"] * 5
    assert {x["cost_usd"] for x in sink.lines} == {0.0}
    assert sink.settles == [(1, 0.0)]  # only the one that reached a thread reserved


async def until_set(event: threading.Event) -> None:
    """Wait on the loop for a thread's event; the ceiling only ends a hang."""
    for _ in range(6000):
        if event.is_set():
            return
        await asyncio.sleep(0.01)
    pytest.fail("the event never came")


@pytest.mark.design("gate.outside_asyncio_refused")
def test_an_async_call_outside_asyncio_fails_closed(gated: None) -> None:
    sink, _ = install(make_plan())
    c = httpx2.AsyncClient(transport=httpx2.MockTransport(answer))
    attempt = c._send_single_request(c.build_request("POST", URL, json=BODY))  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ScrimmageRefused, match="outside asyncio"):
        attempt.send(None)  # driven by hand, as a loop other than asyncio would
    assert sink.lines[0]["reason"] == "unsupported_loop"
    assert sink.lines[0]["by_config"] is True


def test_a_negative_retry_header_counts_as_a_first_attempt(gated: None) -> None:
    sink, _ = install(make_plan())
    client().post(URL, json=BODY, headers={"x-stainless-retry-count": "-1"})
    assert sink.lines[0]["retry"] == 0


@pytest.mark.design("budget.unreachable_refuses")
def test_an_unreachable_control_server_refuses_the_call(gated: None) -> None:
    dead = ControlClient("http://127.0.0.1:9", "t" * 64)
    sink, _ = install(make_plan(budget=1.0), dead)
    with pytest.raises(ScrimmageRefused, match="could not be checked"):
        client().post(URL, json=BODY)
    assert sink.lines[0]["reason"] == "control_unreachable"


@pytest.mark.design("budget.settles_off_the_agents_thread")
def test_the_real_cost_is_settled_by_the_sender_not_the_agent(gated: None) -> None:
    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)
    client().post(URL, json=BODY)
    assert sink.settles == [(1, pytest.approx(0.0000045))]  # 10 in, 5 out, at gpt-4o-mini prices


@pytest.mark.design("budget.failed_call_gives_back")
def test_a_call_that_gets_no_reply_gives_its_reservation_back(gated: None) -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)
    with pytest.raises(httpx2.ConnectError):
        httpx2.Client(transport=httpx2.MockTransport(down)).post(URL, json=BODY)
    assert str(sink.lines[0]["error"]).startswith("ConnectError")
    assert sink.settles == [(1, 0.0)]


def test_an_async_call_that_gets_no_reply_gives_its_reservation_back(gated: None) -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)

    async def go() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(down)) as c:
            await c.post(URL, json=BODY)

    with pytest.raises(httpx2.ConnectError):
        asyncio.run(go())
    assert sink.settles == [(1, 0.0)]


@pytest.mark.design("budget.output_reserve")
def test_a_reservation_uses_max_tokens_or_the_default(gated: None) -> None:
    budget = Budget(limit=1000.0)
    install(make_plan(budget=1000.0, reserve_output_tokens=1000), budget)
    client().post(URL, json={**BODY, "max_tokens": 1})
    small = budget.ledger.spent + budget.ledger.reserved
    assert small < 0.0001  # one output token, not a thousand
    client().post(URL, json=BODY)
    # 1000 output tokens at $0.60 a million is $0.0006 more than 1 output token would be.
    assert budget.ledger.reserved - small == pytest.approx(0.0006, abs=0.00002)


class Chunks(httpx2.SyncByteStream, httpx2.AsyncByteStream):
    """A reply that arrives in pieces, as a real server's does."""

    def __iter__(self) -> Iterator[bytes]:
        yield b'{"usage": {"prompt_tokens": 3,'
        yield b' "completion_tokens": 4}}'

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'{"usage": {"prompt_tokens": 3,'
        yield b' "completion_tokens": 4}}'


def streaming(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, stream=Chunks())


@pytest.mark.design("gate.reply_watched_as_it_passes")
def test_a_reply_in_pieces_is_passed_on_unchanged_and_read_as_it_goes_by(gated: None) -> None:
    sink, _ = install(make_plan())
    response = httpx2.Client(transport=httpx2.MockTransport(streaming)).post(URL, json=BODY)
    assert response.json()["usage"]["completion_tokens"] == 4
    assert sink.lines[0]["tokens"] == {"input": 3, "output": 4, "cached": 0}


def test_a_reply_in_pieces_on_the_async_path(gated: None) -> None:
    sink, _ = install(make_plan())

    async def go() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(streaming)) as c:
            await c.post(URL, json=BODY)

    asyncio.run(go())
    assert sink.lines[0]["tokens"] == {"input": 3, "output": 4, "cached": 0}


@pytest.mark.design("gate.reply_cut_short")
def test_a_reply_the_agent_closes_early_still_records_the_call(gated: None) -> None:
    sink, _ = install(make_plan())
    with httpx2.Client(transport=httpx2.MockTransport(streaming)).stream("POST", URL, json=BODY):
        pass
    assert sink.lines[0]["reply_incomplete"] is True


def test_an_async_reply_closed_early_is_recorded_too(gated: None) -> None:
    sink, _ = install(make_plan())

    async def go() -> None:
        transport = httpx2.MockTransport(streaming)
        async with httpx2.AsyncClient(transport=transport) as c, c.stream("POST", URL, json=BODY):
            pass

    asyncio.run(go())
    assert sink.lines[0]["reply_incomplete"] is True


class Dropped(httpx2.SyncByteStream, httpx2.AsyncByteStream):
    """A connection that drops after the 200."""

    def __iter__(self) -> Iterator[bytes]:
        yield b'{"partial":'
        raise httpx2.ReadError("connection lost")

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'{"partial":'
        raise httpx2.ReadError("connection lost")


def dropping(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, stream=Dropped())


@pytest.mark.design("gate.stream_failure_recorded")
def test_a_connection_dropped_midway_is_recorded_and_still_reaches_the_agent(gated: None) -> None:
    sink, _ = install(make_plan())
    with pytest.raises(httpx2.ReadError, match="connection lost"):
        httpx2.Client(transport=httpx2.MockTransport(dropping)).post(URL, json=BODY)
    line = sink.lines[0]
    assert line["error"] == "ReadError: connection lost" and line["reply_incomplete"] is True
    assert real_error(line) == "model:openai failed with ReadError"


def test_a_connection_dropped_midway_on_the_async_path(gated: None) -> None:
    sink, _ = install(make_plan())

    async def go() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(dropping)) as c:
            await c.post(URL, json=BODY)

    with pytest.raises(httpx2.ReadError):
        asyncio.run(go())
    assert sink.lines[0]["error"] == "ReadError: connection lost"


@pytest.mark.design("record.side_folder_cap")
def test_a_side_folder_item_over_10_mb_is_cut_and_marked() -> None:
    sink = Sink()
    entry = state.blob(b"x" * (state.BLOB_CAP + 5), sink)
    assert entry["cut"] is True and entry["bytes"] == state.BLOB_CAP + 5
    assert len(next(iter(sink.blobs.values()))) == state.BLOB_CAP


def test_secrets_in_a_model_request_never_reach_the_side_folder() -> None:
    sink = Sink()
    state.blob(b'{"key": "sk-proj-' + b"a" * 30 + b'"}', sink)
    assert b"sk-proj" not in next(iter(sink.blobs.values()))


@pytest.mark.design("record.redacts_gate_fields")
def test_a_secret_in_the_path_or_the_model_name_never_reaches_a_line(gated: None) -> None:
    secret = "sk-proj-" + "a" * 30
    sink, _ = install(make_plan())
    client().post(
        f"https://api.openai.com/{secret}/chat/completions", json={**BODY, "model": secret}
    )
    assert secret not in json.dumps(sink.lines)
    assert "[secret removed]" in str(sink.lines[0]["path"])


def test_an_item_with_no_room_is_marked_unsaved() -> None:
    class Full(Sink):
        def put_blob(self, sha: str, data: bytes) -> bool:
            return False

    assert state.blob(b"x", Full())["unsaved"] is True


@pytest.mark.parametrize(
    ("raw", "encoding"),
    [
        (gzip.compress(b"hello", mtime=0), "gzip"),
        (zlib.compress(b"hello"), "deflate"),
        (b"hello", ""),
    ],
)
def test_a_compressed_reply_is_read_for_its_counts(raw: bytes, encoding: str) -> None:
    assert http_gate.decoded(raw, encoding) == b"hello"


def test_a_reply_that_will_not_decompress_stays_as_it_is() -> None:
    assert http_gate.decoded(b"not gzip", "gzip") == b"not gzip"


def bare_library(**parts: object) -> types.ModuleType:
    module = types.ModuleType("httpx2")
    module.__dict__.update(parts)
    return module


def gate_for(plan: Plan) -> tuple[Sink, http_gate.Context, list[str]]:
    sink, stops = Sink(), []
    run = state.RunState(plan, sink, [])
    state.install(run)
    return sink, http_gate.Context(run, Budget(), sink, stopper(stops)), stops


class NoSend:
    pass


class WrongSend:
    def _send_single_request(self, request: object, extra: object) -> None: ...


# Present in the cases about the send function, so only that function can fail the check.
STREAMS = {"SyncByteStream": httpx2.SyncByteStream, "AsyncByteStream": httpx2.AsyncByteStream}


@pytest.mark.design("gate.structural_check")
@pytest.mark.parametrize(
    "parts",
    [
        {},
        {**STREAMS, "Client": NoSend, "AsyncClient": httpx2.AsyncClient},
        {**STREAMS, "Client": httpx2.Client, "AsyncClient": NoSend},
        {**STREAMS, "Client": WrongSend, "AsyncClient": httpx2.AsyncClient},
        {**STREAMS, "Client": httpx2.Client, "AsyncClient": WrongSend},
        {"Client": httpx2.Client, "AsyncClient": httpx2.AsyncClient},
        {
            "Client": httpx2.Client,
            "AsyncClient": httpx2.AsyncClient,
            "SyncByteStream": httpx2.SyncByteStream,
        },
    ],
    ids=[
        "nothing",
        "sync gone",
        "async gone",
        "sync changed",
        "async changed",
        "no stream types",
        "no async stream type",
    ],
)
def test_a_library_the_gate_cannot_replace_stops_the_program(
    gated: None, parts: dict[str, object]
) -> None:
    sink, ctx, stops = gate_for(make_plan())
    http_gate.patch(bare_library(**parts), ctx)
    assert sink.lines[0]["notice"] == "structure"
    assert len(stops) == 1 and "the program is stopped" in stops[0]


@pytest.mark.design("gate.structural_keeps_refusals")
def test_a_library_missing_only_what_faults_need_drops_faults_but_keeps_refusing(
    gated: None,
) -> None:
    plan = make_plan((Fault("model", "status 429", "always"),))
    sink, ctx, stops = gate_for(plan)
    library = bare_library(
        Client=httpx2.Client,
        AsyncClient=httpx2.AsyncClient,
        SyncByteStream=httpx2.SyncByteStream,
        AsyncByteStream=httpx2.AsyncByteStream,
    )
    http_gate.patch(library, ctx)
    assert not ctx.faults and stops == [] and "those do not" in str(sink.lines[0]["message"])
    assert client().post(URL, json=BODY).status_code == 200  # no fault: the call runs
    with pytest.raises(ScrimmageRefused):  # and a write is still refused
        client().post("https://api.openai.com/v1/fine_tuning/jobs", json={})


@pytest.mark.design("gate.newer_version_warns")
def test_a_newer_version_passes_with_a_warning(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(httpx2, "__version__", "2.99.0")
    sink, _ = install(make_plan())
    assert sink.notices[0]["notice"] == "newer_version"
    assert client().post(URL, json=BODY).status_code == 200


def test_a_version_it_cannot_read_is_not_a_warning() -> None:
    assert http_gate.version(types.ModuleType("x")) is None


def test_a_function_with_no_signature_cannot_be_gated() -> None:
    assert http_gate.params(print) is None or http_gate.params(1) is None


REDIRECT = "/v2/chat/completions"


def redirecting(target: str) -> Any:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/chat/completions":
            return httpx2.Response(307, headers={"location": target})
        return httpx2.Response(200, json=REPLY)

    return httpx2.MockTransport(handler)


@pytest.mark.design("gate.redirect_budgeted")
def test_every_hop_of_a_redirect_is_budgeted(gated: None) -> None:
    budget = Budget(limit=100.0)
    sink, _ = install(make_plan(budget=100.0), budget)
    c = httpx2.Client(transport=redirecting(REDIRECT), follow_redirects=True)
    assert c.post(URL, json=BODY).status_code == 200
    assert [x["call"] for x in sink.lines] == ["model:openai", "model:openai"]
    assert len(sink.settles) == 2


@pytest.mark.design("gate.redirect_refused")
def test_a_redirect_to_a_write_on_a_model_host_is_refused(gated: None) -> None:
    sink, _ = install(make_plan())
    c = httpx2.Client(transport=redirecting("/v1/fine_tuning/jobs"), follow_redirects=True)
    with pytest.raises(ScrimmageRefused, match="/v1/fine_tuning/jobs"):
        c.post(URL, json=BODY)
    assert sink.lines[-1]["reason"] == "web_write"


def to_elsewhere(request: httpx2.Request) -> httpx2.Response:
    if request.url.host == "api.openai.com":
        return httpx2.Response(
            307, headers={"location": "http://localhost:9000/v1/chat/completions"}
        )
    return httpx2.Response(200, json=REPLY)


@pytest.mark.design("gate.redirect_off_host_refused")
def test_a_redirect_off_the_model_hosts_is_refused_and_named(gated: None) -> None:
    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)
    c = httpx2.Client(transport=httpx2.MockTransport(to_elsewhere), follow_redirects=True)
    with pytest.raises(ScrimmageRefused, match="localhost, which is not a model host"):
        c.post(URL, json=BODY)
    line = sink.lines[0]
    assert line["by_config"] is True
    assert (line["action"], line["reason"]) == ("refused", "redirect_off_host")
    assert "localhost" in str(line["mistake"])
    assert budget.ledger.reserved > 0 and len(sink.settles) == 1
    assert sink.settles[0][1] == line["cost_usd"] and line["cost_estimated"] is True
    assert isinstance(line["cost_usd"], float) and line["cost_usd"] > 0


class Closing(httpx2.AsyncByteStream):
    """A reply body whose close hangs until cancelled, or fails."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.closing = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b""

    async def aclose(self) -> None:
        self.closing.set()
        if self.error is not None:
            raise self.error
        await asyncio.Event().wait()


def closing_redirect(stream: Closing) -> httpx2.AsyncClient:
    async def answer(request: httpx2.Request) -> httpx2.Response:
        headers = {"location": "http://localhost:9000/v1/chat/completions"}
        return httpx2.Response(307, headers=headers, stream=stream)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(answer))


@pytest.mark.design("gate.redirect_cancel_while_closing")
def test_a_cancel_while_closing_an_off_host_reply_keeps_its_line_and_settlement(
    gated: None,
) -> None:
    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)

    async def go() -> None:
        stream = Closing()
        task = asyncio.create_task(closing_redirect(stream).post(URL, json=BODY))
        await stream.closing.wait()
        task.cancel()
        await task

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    line = sink.lines[-1]
    assert (line["action"], line["reason"]) == ("refused", "redirect_off_host")
    assert len(sink.settles) == 1 and sink.settles[0][1] == line["cost_usd"]


def test_a_failed_close_of_an_off_host_reply_still_refuses(gated: None) -> None:
    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)

    async def go() -> None:
        await closing_redirect(Closing(OSError("dropped"))).post(URL, json=BODY)

    with pytest.raises(ScrimmageRefused, match="not a model host"):
        asyncio.run(go())
    assert sink.lines[-1]["reason"] == "redirect_off_host" and len(sink.settles) == 1


def test_a_failed_close_of_an_off_host_reply_still_refuses_when_sync(gated: None) -> None:
    class Failing(httpx2.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield b""

        def close(self) -> None:
            raise OSError("dropped")

    def answer(request: httpx2.Request) -> httpx2.Response:
        headers = {"location": "http://localhost:9000/v1/chat/completions"}
        return httpx2.Response(307, headers=headers, stream=Failing())

    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)
    with pytest.raises(ScrimmageRefused, match="not a model host"):
        httpx2.Client(transport=httpx2.MockTransport(answer)).post(URL, json=BODY)
    assert sink.lines[-1]["reason"] == "redirect_off_host" and len(sink.settles) == 1


@pytest.mark.design("gate.redirect_bad_location")
def test_a_redirect_to_a_broken_address_keeps_its_line_and_httpx2_error(gated: None) -> None:
    def broken(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(307, headers={"location": "http://exa mple:notaport/x"})

    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)
    c = httpx2.Client(transport=httpx2.MockTransport(broken), follow_redirects=True)
    with pytest.raises(httpx2.RemoteProtocolError):
        c.post(URL, json=BODY)
    assert sink.lines[0]["status"] == 307
    assert len(sink.settles) == 1


@pytest.mark.design("gate.redirect_off_host_refused_async")
def test_a_redirect_off_the_model_hosts_is_refused_on_the_async_path(gated: None) -> None:
    sink, _ = install(make_plan())

    async def go() -> None:
        transport = httpx2.MockTransport(to_elsewhere)
        async with httpx2.AsyncClient(transport=transport, follow_redirects=True) as c:
            await c.post(URL, json=BODY)

    with pytest.raises(ScrimmageRefused, match="not a model host"):
        asyncio.run(go())
    assert sink.lines[0]["reason"] == "redirect_off_host"


def test_a_redirect_to_a_named_gateway_is_followed(gated: None) -> None:
    def to_gateway(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "api.openai.com":
            target = "https://gateway.acme.internal/v1/chat/completions"
            return httpx2.Response(307, headers={"location": target})
        return httpx2.Response(200, json=REPLY)

    sink, _ = install(make_plan())
    c = httpx2.Client(transport=httpx2.MockTransport(to_gateway), follow_redirects=True)
    assert c.post(URL, json=BODY).status_code == 200
    assert len(sink.lines) == 2


@pytest.mark.design("gate.resend_decided_again")
def test_a_request_sent_again_is_decided_again(gated: None) -> None:
    install(make_plan((Fault("model", "status 429", "always"),)))
    c = client()
    request = c.build_request("POST", URL, json=BODY)
    assert [c.send(request).status_code for _ in range(3)] == [429, 429, 429]


@pytest.mark.design("record.no_query_string")
def test_a_query_string_never_reaches_the_record(gated: None) -> None:
    sink, _ = install(make_plan())
    with pytest.raises(ScrimmageRefused):
        client().post("https://api.openai.com/v1/fine_tuning/jobs?api_key=hunter2", json={})
    assert "hunter2" not in json.dumps(sink.lines)


@pytest.mark.design("gate.host_and_path")
def test_a_chat_path_on_another_host_is_not_a_model_call(gated: None) -> None:
    sink, _ = install(make_plan())
    with pytest.raises(ScrimmageRefused):
        client().post("https://chat.acme.internal/v1/chat/completions", json=BODY)
    assert sink.lines[0]["call"] == "http:chat.acme.internal"


def test_a_get_on_a_chat_path_is_not_a_model_call(gated: None) -> None:
    sink, _ = install(make_plan())
    client().get(URL)
    assert sink.lines[0]["kind"] == "http"


@pytest.mark.design("budget.interrupted_call_costs")
def test_a_call_that_was_sent_but_got_no_reply_is_charged_its_input(gated: None) -> None:
    def hung(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    sink, _ = install(make_plan(budget=1.0), Budget(limit=1.0))
    with pytest.raises(httpx2.ReadTimeout):
        httpx2.Client(transport=httpx2.MockTransport(hung)).post(URL, json=BODY)
    assert sink.settles[0][1] > 0
    assert sink.lines[0]["cost_estimated"] is True


@pytest.mark.design("budget.bad_usage_estimated")
@pytest.mark.parametrize(
    "usage",
    [
        {"total_tokens": 10},
        {"prompt_tokens": "9", "completion_tokens": 1},
        {"prompt_tokens": -5, "completion_tokens": 1},
        {"prompt_tokens": 10**400, "completion_tokens": 1},
        {"prompt_tokens": 9},
        {"prompt_tokens": 9, "completion_tokens": None},
        {"prompt_tokens": True, "completion_tokens": 1},
        {"prompt_tokens": 9, "completion_tokens": True},
    ],
)
def test_counts_that_make_no_sense_are_estimated(gated: None, usage: dict[str, object]) -> None:
    def odd(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=json.dumps({"usage": usage}).encode())

    sink, _ = install(make_plan())
    assert (
        httpx2.Client(transport=httpx2.MockTransport(odd)).post(URL, json=BODY).status_code == 200
    )
    line = sink.lines[0]
    assert line["cost_estimated"] is True
    assert isinstance(line["cost_usd"], float) and line["cost_usd"] >= 0


@pytest.mark.design("gate.cost_code_never_raises")
def test_a_failure_in_the_cost_code_never_reaches_the_agent(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(body: bytes) -> None:
        raise ArithmeticError

    sink, _ = install(make_plan())
    monkeypatch.setattr(OpenAI, "usage", staticmethod(boom))
    assert client().post(URL, json=BODY).status_code == 200
    assert sink.lines[0]["cost_usd"] is None


def test_a_model_call_is_read_by_the_provider_the_patches_above_reach(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control of the patches on OpenAI's methods: a model call does go through them, so
    a patch that is never reached would show here."""
    read: list[bytes] = []
    original = OpenAI.request_fields

    def spy(body: bytes) -> Fields | None:
        read.append(body)
        return original(body)

    sink, _ = install(make_plan())
    monkeypatch.setattr(OpenAI, "request_fields", staticmethod(spy))
    assert client().post(URL, json=BODY).status_code == 200
    assert read, "the gate did not read the model body through the provider"
    assert sink.lines[0]["cost_usd"] is not None


@pytest.mark.design("budget.no_price_is_null")
def test_with_no_price_the_cost_is_null_not_zero(gated: None) -> None:
    sink, _ = install(make_plan())
    client().post(URL, json={**BODY, "model": "acme-llama-70b"})
    assert sink.lines[0]["cost_usd"] is None and sink.lines[0]["cost_estimated"] is False


@pytest.mark.design("budget.reads_cost_nothing")
def test_a_free_read_on_a_priced_model_records_no_cost(gated: None) -> None:
    sink, _ = install(make_plan())
    url = "https://api.openai.com/v1/responses/input_tokens"
    client().post(url, json={"model": "gpt-4o-mini", "input": "hi"})
    assert (sink.lines[0]["cost_usd"], sink.lines[0]["cost_estimated"]) == (0.0, False)


def test_an_absurd_max_tokens_does_not_reach_the_agent(gated: None) -> None:
    budget = Budget(limit=1000.0)
    install(make_plan(budget=1000.0), budget)
    assert client().post(URL, json={**BODY, "max_tokens": 10**400}).status_code == 200


@pytest.mark.design("record.cut_size_true")
def test_a_huge_reply_records_its_true_size(gated: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_gate, "BLOB_CAP", 10)
    monkeypatch.setattr(state, "BLOB_CAP", 10)
    sink, _ = install(make_plan())
    response = httpx2.Client(transport=httpx2.MockTransport(streaming)).post(URL, json=BODY)
    assert len(response.content) == 55
    result = sink.lines[0]["result"]
    assert isinstance(result, dict) and result["bytes"] == 55 and result["cut"] is True


@pytest.mark.design("gate.unreadable_body_refused")
@pytest.mark.parametrize("content", [gzip.compress(b'{"tools": []}', mtime=0), b""])
def test_a_chat_body_the_gate_cannot_read_is_refused(gated: None, content: bytes) -> None:
    sink, _ = install(make_plan())
    with pytest.raises(ScrimmageRefused, match="cannot read"):
        client().post(URL, content=content)
    assert sink.lines[0]["reason"] == "unreadable_body"
    assert sink.lines[0]["by_config"] is True


def test_a_streamed_chat_body_is_refused(gated: None) -> None:
    install(make_plan())
    with pytest.raises(ScrimmageRefused, match="cannot read"):
        client().post(URL, content=iter([b'{"tools": []}']))


@pytest.mark.design("gate.exit_finishes_open_replies")
def test_at_exit_a_reply_never_read_is_recorded_and_settled(gated: None) -> None:
    budget = Budget(limit=1.0)
    sink, ctx = install(make_plan(budget=1.0), budget)
    run = state.current()  # a reply not read to its end is its run's, not the process's
    assert run is not None
    c = httpx2.Client(transport=httpx2.MockTransport(streaming))
    response = c.send(c.build_request("POST", URL, json=BODY), stream=True)
    assert sink.lines == [] and len(run.open) == 1
    ctx.close_open()
    assert sink.lines[0]["reply_incomplete"] is True and len(sink.settles) == 1
    assert run.open == set()
    response.close()
    assert len(sink.lines) == 1  # finished once


@pytest.mark.design("gate.injected_reply_elapsed")
def test_an_injected_reply_is_complete_for_the_code_reading_it(gated: None) -> None:
    install(make_plan((Fault("model", "status 429", "always"),)))
    response = client().post(URL, json=BODY)
    assert response.elapsed.total_seconds() == 0


@pytest.mark.design("model.error_body_reaches_agent")
def test_the_library_reads_the_injected_body(gated: None) -> None:
    install(make_plan((Fault("model", "status 429", "always"),)))
    api = openai.OpenAI(api_key="test", max_retries=0, http_client=client())
    with pytest.raises(openai.RateLimitError) as caught:
        api.chat.completions.create(model="gpt-4o-mini", messages=[])
    assert caught.value.code == "rate_limit_exceeded"
    assert (
        isinstance(caught.value.body, dict) and "Rate limit reached" in caught.value.body["message"]
    )


def two_calls() -> tuple[Any, Any]:
    return httpx2.Request("POST", URL, json=BODY), httpx2.Request("POST", URL, json={"a": 1})


@pytest.mark.design("schedule.key_names_the_sender")
def test_identical_requests_from_two_senders_keep_their_own_numbers(gated: None) -> None:
    _, ctx = install(make_plan())
    request, _ = two_calls()
    body = http_gate.body_of(request) or b""
    bound = ctx.bound(cast(state.RunState, state.current()))
    one, two = (http_gate.describe(bound, request, who, body) for who in ("sender-a", "sender-b"))
    assert one is not None and two is not None and one.key != two.key


@pytest.mark.design("schedule.key_names_the_body")
def test_two_requests_from_one_sender_keep_their_own_numbers(gated: None) -> None:
    plan = make_plan((Fault("model", "status 429", "requests 1"),))
    _, ctx = install(plan)
    first, second = two_calls()
    first_body, second_body = (http_gate.body_of(r) or b"" for r in (first, second))
    counters = Counters(plan)
    bound = ctx.bound(cast(state.RunState, state.current()))
    a = http_gate.describe(bound, first, "sender-a", first_body)
    b = http_gate.describe(bound, second, "sender-a", second_body)
    assert a is not None and b is not None
    counters.note(a)
    counters.note(b)
    retry_of_a = dataclasses.replace(a, retry=1)
    assert counters.note(retry_of_a) == [1]  # the first request's number, not the second's


@pytest.mark.design("model.read_paths_free")
def test_a_moderation_is_a_labelled_read_that_needs_no_price(gated: None) -> None:
    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)
    url = "https://api.openai.com/v1/moderations"
    assert (
        client().post(url, json={"model": "omni-moderation-latest", "input": "hi"}).status_code
        == 200
    )
    assert sink.lines[0]["call"] == "model:openai/moderations"
    assert budget.ledger.reserved == 0.0


@pytest.mark.design("budget.price_line_is_toml")
def test_the_suggested_price_line_is_valid_toml_for_a_gateway_name(gated: None) -> None:
    install(make_plan(budget=1.0), Budget(limit=1.0))
    model = "acme/llama-3.1"
    with pytest.raises(ScrimmageRefused) as refused:
        client().post(URL, json={**BODY, "model": model})
    line = str(refused.value).split("such as ")[1].split(" (dollars")[0]
    assert tomllib.loads(line) == {model: {"input": 0.15, "output": 0.60}}


@pytest.mark.design("gate.refusal_text_redacted")
def test_a_secret_never_reaches_the_agent_in_a_refusal(gated: None) -> None:
    secret = "sk-proj-" + "a" * 30
    install(make_plan(budget=1.0), Budget(limit=1.0))
    with pytest.raises(ScrimmageRefused) as refused:
        client().post(URL, json={**BODY, "model": secret})
    assert secret not in str(refused.value)


@pytest.mark.design("record.model_lines_kept")
def test_a_model_line_waits_for_room_rather_than_being_dropped(gated: None) -> None:
    kept: list[bool] = []

    class Keeping(Sink):
        def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
            if line.get("notice") != "newer_version":
                kept.append(keep)
            return True

    run = state.RunState(make_plan(), Keeping(), [])
    state.install(run)
    http_gate.patch(httpx2, http_gate.Context(run, Budget(), Sink(), stopper([])))
    client().post(URL, json=BODY)
    assert kept == [True]


@pytest.mark.design("gate.line_fields_scrubbed")
def test_a_secret_in_a_list_on_a_line_is_removed(gated: None) -> None:
    secret = "sk-proj-" + "a" * 30
    sink, _ = install(make_plan())
    spec = {"type": "function", "function": {"name": secret, "parameters": {}}}
    with pytest.raises(ScrimmageRefused):
        client().post(URL, json={**BODY, "tools": [spec]})
    assert sink.lines[0]["unseen_tools"] == ["[secret removed]"]


MAIN = {**BODY, "model": "gpt-4.1"}
EMBEDDINGS = "https://api.openai.com/v1/embeddings"
ON_MAIN = Fault("model", "status 429", "always", model="gpt-4.1")
ON_EMBEDDING = Fault("model:*/embeddings", "status 429", "always", model="main-embedding")


def sends(seen: list[httpx2.Request]) -> httpx2.Client:
    def keep(request: httpx2.Request) -> httpx2.Response:
        request.read()
        seen.append(request)
        return httpx2.Response(200, json=REPLY)

    return httpx2.Client(transport=httpx2.MockTransport(keep))


def generated() -> Iterator[bytes]:
    yield b'{"model": "main-embedding", "input": "hi"}'


@pytest.mark.design("gate.model_name_fires")
def test_the_gate_fires_on_the_named_model_and_sends_the_other(gated: None) -> None:
    sink, _ = install(make_plan((ON_MAIN,)))
    seen: list[httpx2.Request] = []
    assert sends(seen).post(URL, json=BODY).status_code == 200
    assert sends(seen).post(URL, json=MAIN).status_code == 429
    assert len(seen) == 1
    assert [(x["model"], x["action"]) for x in sink.lines] == [
        ("gpt-4o-mini", "real"),
        ("gpt-4.1", "fault"),
    ]


@pytest.mark.design("gate.model_name_alias")
def test_a_gateways_alias_is_matched_as_your_code_sends_it(gated: None) -> None:
    fault = Fault("model", "status 429", "always", model="smart")
    sink, _ = install(make_plan((fault,)))
    url = "https://gateway.acme.internal/v1/chat/completions"
    assert client().post(url, json={**BODY, "model": "smart"}).status_code == 429
    assert sink.lines[0]["model"] == "smart"


@pytest.mark.design("gate.no_name_refused")
@pytest.mark.parametrize(
    "send",
    [
        {"content": gzip.compress(b'{"model": "main-embedding"}', mtime=0)},
        {"content": b'{"model": "main-embedding"', "headers": {"content-type": "text/plain"}},
        {"content": b"[1, 2]"},
        {"content": b""},
        {"json": {"input": "hi"}},
        {"json": {"model": "", "input": "hi"}},
        {"json": {"model": 5, "input": "hi"}},
        {"json": {"model": None, "input": "hi"}},
        {"json": {"model": ["main-embedding"], "input": "hi"}},
        {"files": {"file": ("a.jsonl", b'{"model": "main-embedding"}')}},
    ],
    ids=[
        "compressed",
        "cut short",
        "not an object",
        "empty",
        "no model",
        "blank model",
        "number",
        "null",
        "list",
        "multipart",
    ],
)
def test_a_call_with_no_readable_name_is_refused_and_never_sent(
    gated: None, send: dict[str, Any]
) -> None:
    sink, _ = install(make_plan((ON_EMBEDDING,)))
    seen: list[httpx2.Request] = []
    with pytest.raises(ScrimmageRefused, match="has no model name Scrimmage can read"):
        sends(seen).post(EMBEDDINGS, **send)
    assert seen == []
    assert sink.lines[0]["reason"] == "unreadable_model"
    assert sink.lines[0]["by_config"] is True
    assert "mistake" in sink.lines[0]


@pytest.mark.design("gate.no_name_streamed")
def test_a_streamed_body_is_refused_and_is_not_used_up(gated: None) -> None:
    sink, _ = install(make_plan((ON_EMBEDDING,)))
    body = generated()
    with pytest.raises(ScrimmageRefused, match="has no model name Scrimmage can read"):
        client().post(EMBEDDINGS, content=body)
    assert sink.lines[0]["reason"] == "unreadable_model"
    assert next(body, None) is not None  # the gate left it as it found it


@pytest.mark.design("gate.no_name_async")
def test_an_async_call_with_no_readable_name_is_refused(gated: None) -> None:
    sink, _ = install(make_plan((ON_EMBEDDING,)))

    async def send() -> None:
        transport = httpx2.MockTransport(answer)
        async with httpx2.AsyncClient(transport=transport) as async_client:
            await async_client.post(EMBEDDINGS, content=gzip.compress(b"{}", mtime=0))

    with pytest.raises(ScrimmageRefused, match="has no model name Scrimmage can read"):
        asyncio.run(send())
    assert sink.lines[0]["reason"] == "unreadable_model"


@pytest.mark.design("gate.no_name_chat")
def test_a_chat_body_with_no_name_is_refused_for_that_reason(gated: None) -> None:
    sink, _ = install(make_plan((ON_MAIN,)))
    with pytest.raises(
        ScrimmageRefused, match=r'plain JSON with a model field.*needs a price, as "" under'
    ):
        client().post(URL, json={"messages": []})
    assert sink.lines[0]["reason"] == "unreadable_model"


@pytest.mark.design("gate.no_name_other_label_runs")
def test_an_unreadable_embedding_runs_under_a_fault_on_chat(gated: None) -> None:
    sink, _ = install(make_plan((ON_MAIN,)))
    assert client().post(EMBEDDINGS, content=gzip.compress(b"{}", mtime=0)).status_code == 200
    assert sink.lines[0]["action"] == "real"


@pytest.mark.design("proxy.unchanged_request")
@pytest.mark.parametrize("model", ["gpt-4o-mini", "gpt-4.1"], ids=["other model", "named, past it"])
def test_reading_the_name_leaves_every_byte_of_the_request_as_it_was(
    gated: None, model: str
) -> None:
    fault = Fault("model", "status 429", "first 1", model="gpt-4.1")
    install(make_plan((fault,)))
    # Odd spacing, an odd key order and an escape: any rewrite of the JSON would show.
    content = b'{ "stream":false,\n  "messages" : [],\t"m\\u006fdel2": 1, "model":"%s"  }' % (
        model.encode()
    )
    headers = {"x-odd-header": "Kept As Sent", "content-type": "application/json"}
    built = httpx2.Request("POST", URL, content=content, headers=headers)
    seen: list[httpx2.Request] = []
    sender = sends(seen)
    sender.post(URL, json=MAIN)  # uses up the fault, so the request under test is sent
    sender.send(built)
    assert seen[-1].content == content
    assert seen[-1].headers.raw == built.headers.raw


@pytest.mark.design("gate.one_source_for_the_name")
@pytest.mark.parametrize("value", [None, 5, {"a": 1}, ["gpt-4.1"], True], ids=str)
def test_a_name_that_is_not_text_is_recorded_as_no_name(gated: None, value: object) -> None:
    sink, _ = install(make_plan())
    client().post(EMBEDDINGS, json={"model": value, "input": "hi"})
    assert sink.lines[0]["model"] == ""


@pytest.mark.design("gate.no_price_with_no_name")
@pytest.mark.parametrize("value", [None, 5], ids=str)
def test_the_budget_refuses_a_call_with_no_name_as_having_no_price(
    gated: None, value: object
) -> None:
    sink, _ = install(make_plan(budget=1.0))
    with pytest.raises(ScrimmageRefused, match="this model call sends no model name"):
        client().post(EMBEDDINGS, json={"model": value, "input": "hi"})
    assert sink.lines[0]["reason"] == "no_price"


@pytest.mark.design("gate.price_uses_the_name")
def test_a_named_call_still_reserves_at_its_price(gated: None) -> None:
    budget = Budget(1.0)
    sink, _ = install(make_plan(budget=1.0), budget)
    assert client().post(URL, json=BODY).status_code == 200
    cost = sink.lines[0]["cost_usd"]
    assert sink.lines[0]["model"] == "gpt-4o-mini" and isinstance(cost, float) and cost > 0


@pytest.mark.design("gate.no_price_line_is_bounded")
def test_the_no_price_message_cannot_forge_a_line_or_run_on(gated: None) -> None:
    sink, _ = install(make_plan(budget=1.0))
    name = "a\n\x1b[31m" + "x" * 200_000
    with pytest.raises(ScrimmageRefused) as caught:
        client().post(URL, json={**BODY, "model": name})
    message = str(caught.value)
    assert len(message) < 500 and "\n" not in message and "\x1b" not in message
    assert sink.lines[0]["reason"] == "no_price"


@pytest.mark.design("gate.no_price_keeps_a_short_name")
def test_the_no_price_message_keeps_a_short_name_whole(gated: None) -> None:
    install(make_plan(budget=1.0))
    with pytest.raises(ScrimmageRefused, match=r"model 'llama-70b'.*such as \"llama-70b\" ="):
        client().post(URL, json={**BODY, "model": "llama-70b"})


@pytest.mark.design("gate.no_price_for_no_name")
def test_a_call_with_no_name_is_told_to_send_one_or_price_the_empty_key(gated: None) -> None:
    install(make_plan(budget=1.0))
    with pytest.raises(ScrimmageRefused) as caught:
        client().post(URL, json={"messages": []})
    message = str(caught.value)
    assert "sends no model name" in message and "send model on the call" in message
    assert 'as "" = {input = 0.15, output = 0.60}' in message
    assert "model ''" not in message


@pytest.mark.design("gate.no_price_whole_key")
def test_a_name_under_the_cap_is_given_whole_as_its_price_key(gated: None) -> None:
    install(make_plan(budget=1.0))
    name = "arn:aws:bedrock:us-east-1:123456789012:" + "x" * 240
    with pytest.raises(ScrimmageRefused) as caught:
        client().post(URL, json={**BODY, "model": name})
    assert f'such as "{name}" = ' in str(caught.value)


@pytest.mark.design("gate.no_price_too_long")
def test_a_name_over_the_cap_gets_no_cut_key(gated: None) -> None:
    install(make_plan(budget=1.0))
    with pytest.raises(ScrimmageRefused) as caught:
        client().post(URL, json={**BODY, "model": "y" * (http_gate.PRICE_KEY_CAP + 1)})
    message = str(caught.value)
    assert "too long to show whole" in message and "such as" not in message


@pytest.mark.design("gate.empty_price_key_prices_no_name")
def test_the_empty_price_key_prices_a_call_with_no_name(gated: None) -> None:
    sink, _ = install(make_plan(budget=1.0, prices=(("", Rates(2.0, 8.0)),)))
    assert client().post(URL, json={"messages": []}).status_code == 200
    cost = sink.lines[0]["cost_usd"]
    assert sink.lines[0]["action"] == "real" and isinstance(cost, float) and cost > 0


@pytest.mark.design("web.near_mock_warning")
def test_a_web_read_and_a_web_write_that_miss_write_the_evidence() -> None:
    mocks = (Mock("http:x.acme", None, None, "GET", "/stock/42"),)
    sink = Sink()
    run = state.RunState(Plan("run-1", "t", "row", mocks, (), (), (), 60.0), sink, [])
    read = run.decide(Call("http", "http:x.acme", "/stock/SKU-42", method="GET"), {})
    run.finish(read)
    write = run.decide(Call("http", "http:x.acme", "/stock/42", method="POST"), {})
    run.finish(write, error=run.refusal(write, "POST /stock/42"))
    first, second = sink.lines[:2]
    assert first["action"] == "real" and "near_mock" not in first
    miss = cast("dict[str, Any]", first["mock_miss"])
    assert (miss["reason"], miss["method"], miss["path"]) == ("request", "GET", "/stock/SKU-42")
    assert (miss["nearest"]["path"], miss["nearest"]["differs"]) == ("/stock/42", ["path"])
    assert second["action"] == "refused"
    assert cast("dict[str, Any]", second["mock_miss"])["nearest"]["differs"] == ["method"]
    path = Path(plan_module.__file__).parent / "schemas" / "record.v1.json"
    validator = jsonschema.Draft202012Validator(json.loads(path.read_text()))
    for line in (first, second):
        validator.validate(line)


def test_the_setup_reasons_are_mistakes_the_agent_did_not_choose() -> None:
    assert set(http_gate.SETUP_REASONS) <= set(http_gate.MISTAKE_REASONS)
    assert not set(http_gate.SETUP_REASONS) & set(STOP_TEST)
    assert set(http_gate.SETUP_REASONS) == {
        "hosted",
        "unreadable_body",
        "unreadable_model",
        "output_limit",
        "redirect_off_host",
        "unsupported_loop",
        "unbudgeted_client",
        "unsupported_request",
    }


def test_a_recorded_web_request_names_a_credential_by_its_token_header_and_a_changed_path() -> None:
    reply = httpx2.Response(200, headers={"content-type": "text/plain"}, text="ok")
    plain = httpx2.Request("GET", "https://api.acme.internal/orders/1?page=2")
    secret = "sk-" + "a1b2c3d4" * 3
    leaky = httpx2.Request("GET", f"https://api.acme.internal/keys/{secret}")
    vault = httpx2.Request("GET", "https://api.acme.internal/x", headers={"X-Vault-Token": "s.abc"})
    kept = http_gate.web_recorded(plain, reply, b"ok", "identity")
    assert "code" not in kept  # an ordinary request is recorded
    assert kept["path_changed"] is False
    assert http_gate.web_recorded(leaky, reply, b"ok", "identity")["path_changed"] is True
    capital = httpx2.Request(
        "GET", "https://api.acme.internal/keys/" + "AK" + "IA" + "ABCDEFGHIJKLMNOP"
    )
    assert http_gate.web_recorded(capital, reply, b"ok", "identity")["path_changed"] is True
    refused = http_gate.web_recorded(vault, reply, b"ok", "identity")
    assert refused["code"] == "credential"  # a Vault token header says whose API it is
    assert "Vault" in cast("str", refused["why"])


def test_a_client_whose_transport_cannot_be_looked_up_is_not_in_process() -> None:
    """In process means no gate decides the request. A lookup that fails is decided like any
    other request, never waved through."""

    class Broken:
        def _transport_for_url(self, url: object) -> object:
            raise RuntimeError("a library this version does not know")

    request = httpx2.Request("GET", "https://api.acme.internal/orders/1")
    assert http_gate.in_process(Broken(), request) is False
    assert http_gate.in_process(object(), request) is False  # no lookup at all
    assert http_gate.in_process(httpx2.Client(), request) is False  # a real network client


def web_plan(mocks: tuple[Mock, ...] = (), faults: tuple[Fault, ...] = ()) -> Plan:
    return Plan(
        "run-1", "t", "row", mocks, faults, (), (), 60.0,
        model_hosts=(ModelHost("gateway.acme.internal", "openai"),),
    )  # fmt: skip


def counted(
    body: bytes = b"real", *, headers: dict[str, str] | None = None
) -> tuple[list[httpx2.Request], httpx2.MockTransport]:
    """A transport that keeps every request that reaches it."""
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, content=body, headers=headers or {})

    return seen, httpx2.MockTransport(handler)


@pytest.mark.design("gate.mock_never_sent")
@pytest.mark.parametrize(
    ("status", "states_length"),
    [(200, True), (201, True), (205, True), (303, True), (204, False), (304, False)],
)
def test_a_mocked_web_request_is_answered_by_the_mock_and_never_sent(
    gated: None, status: int, states_length: bool
) -> None:
    mock = Mock("http:x.acme", None, None, "GET", "/stock", status=status, json={"n": 1})
    sink, _ = install(web_plan((mock,)))
    seen, transport = counted()
    sync_reply = httpx2.Client(transport=transport).get("https://x.acme/stock")

    async def later() -> httpx2.Response:
        async with httpx2.AsyncClient(transport=transport) as c:
            return await c.get("https://x.acme/stock")

    for response in (sync_reply, asyncio.run(later())):
        assert response.status_code == status and response.json() == {"n": 1}
        assert ("content-length" in response.headers) is states_length
    assert seen == []
    assert [line["action"] for line in sink.lines] == ["mock", "mock"]


def test_a_mock_with_no_body_gives_an_empty_reply_with_no_type(gated: None) -> None:
    install(web_plan((Mock("http:x.acme", None, None, "GET", "/empty", status=204),)))
    seen, transport = counted()
    response = httpx2.Client(transport=transport).get("https://x.acme/empty")
    assert (response.status_code, response.content, seen) == (204, b"", [])
    assert "content-type" not in response.headers


def test_a_mock_keeps_its_own_content_type_and_names_one_only_when_it_has_none(
    gated: None,
) -> None:
    mocks = (
        Mock("http:x.acme", None, None, "GET", "/own", json={}, headers=(("Content-Type", "a/b"),)),
        Mock("http:x.acme", None, None, "GET", "/json", json={}),
        Mock("http:x.acme", None, None, "GET", "/text", text="hi"),
    )
    install(web_plan(mocks))
    client = httpx2.Client(transport=counted()[1])
    assert client.get("https://x.acme/own").headers["content-type"] == "a/b"
    assert client.get("https://x.acme/json").headers["content-type"] == "application/json"
    text = client.get("https://x.acme/text")
    assert text.headers["content-type"] == "text/plain; charset=utf-8" and text.text == "hi"


def test_the_line_of_a_changed_mock_records_the_mocks_own_body(gated: None) -> None:
    mock = Mock("http:x.acme", None, None, "GET", "/note", text="hello")
    fault = Fault("http:x.acme", "append", "always", text="!!")
    sink, _ = install(web_plan((mock,), (fault,)))
    seen, transport = counted()
    response = httpx2.Client(transport=transport).get("https://x.acme/note")
    assert response.text == "hello!!" and seen == []
    result = cast("dict[str, Any]", sink.lines[0]["result"])
    assert (sink.lines[0]["action"], result["bytes"]) == ("fault", 5)


def test_a_web_request_outside_asyncio_is_not_a_model_call_and_goes_on(gated: None) -> None:
    sink, _ = install(web_plan())
    c = httpx2.AsyncClient(transport=counted()[1])
    attempt = c._send_single_request(c.build_request("GET", "https://x.acme/stock"))  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(StopIteration):
        attempt.send(None)  # driven by hand: nothing waits, so it finishes at once
    assert sink.lines[0]["action"] == "real"
    assert sink.lines[0].get("reason") != "unsupported_loop"


@pytest.mark.parametrize(
    ("size", "changed"), [(9, True), (10, True), (11, False)], ids=["under", "at", "over"]
)
def test_a_reply_is_changed_up_to_the_cap_and_left_whole_over_it(
    gated: None, monkeypatch: pytest.MonkeyPatch, size: int, changed: bool
) -> None:
    monkeypatch.setattr(http_gate, "WEB_CAP", 10)
    fault = Fault("http:x.acme", "append", "always", text="!")
    sink, _ = install(web_plan((), (fault,)))
    types_ = {"content-type": "text/plain"}
    for headers in (types_, {**types_, "content-length": str(size)}):
        sink.lines.clear()
        _, transport = counted(b"x" * size, headers=headers)
        response = httpx2.Client(transport=transport).get("https://x.acme/stock")
        assert response.text == "x" * size + ("!" if changed else "")
        assert ("changed" in sink.lines[0]) is changed
        assert ("unchanged" in sink.lines[0]) is not changed


def timed_plan(seconds: float) -> Plan:
    return Plan("run-1", "t", "row", (), (), (), (), seconds)


@pytest.mark.parametrize(
    ("limit", "elapsed", "own", "waits"),
    [
        (100.0, 0.0, True, 30.0),  # the cap
        (100.0, 90.0, True, 5.0),  # half of what is left
        (100.0, 120.0, True, 0.0),  # nothing left is never negative
        (100.0, 0.0, False, 90.0),  # until a tenth of the limit short of it
        (20.0, 0.0, False, 18.0),
        (100.0, 95.0, False, 0.0),
    ],
)
def test_the_wait_for_the_budget_is_short_on_itself_and_long_on_other_runs(
    limit: float, elapsed: float, own: bool, waits: float
) -> None:
    assert http_gate.budget_wait(timed_plan(limit), elapsed, own=own) == waits


class Jitter:
    """Stands in for the program's own random source: always the top or the bottom."""

    def __init__(self, top: bool) -> None:
        self.top = top

    def uniform(self, low: float, high: float) -> float:
        return high if self.top else low


@pytest.mark.parametrize(
    ("hint", "step"),
    [
        (None, http_gate.WAIT_STEP_S),
        (1.0, 1.0),
        (ASK_MAX_S, ASK_MAX_S),
        (ASK_MAX_S + 1, http_gate.WAIT_STEP_S),
        (0.0, http_gate.WAIT_STEP_S),
        (-1.0, http_gate.WAIT_STEP_S),
        (float("nan"), http_gate.WAIT_STEP_S),
        (float("inf"), http_gate.WAIT_STEP_S),
    ],
)
def test_a_held_call_asks_again_after_half_the_hint_and_up_to_all_of_it(
    monkeypatch: pytest.MonkeyPatch, hint: float | None, step: float
) -> None:
    monkeypatch.setattr(http_gate, "JITTER", Jitter(top=False))
    assert http_gate.next_ask_s(hint) == step / 2
    monkeypatch.setattr(http_gate, "JITTER", Jitter(top=True))
    assert http_gate.next_ask_s(hint) == step


def test_a_call_waits_on_itself_when_its_own_and_ended_holds_leave_no_room() -> None:
    holds = (Held("r", "a", 1.0), Held("z", "b", 2.0), Held("q", "c", 1.0, ended=True))

    def short(limit: float) -> Shortfall:
        return Shortfall("held", 1.0, 1.0, 4.0, limit, 1, holds)

    # spent 1 + ended 1 + its own 1 + the call 1 is 4, and another run's hold is not its own
    assert http_gate.waits_on_itself(short(3.0), "r") is True
    assert http_gate.waits_on_itself(short(4.0), "r") is False
    assert http_gate.waits_on_itself(short(4.5), "r") is False


def shortfall(why: str, holds: int = 0, usd: float = 0.01, limit: float = 0.05) -> Shortfall:
    named = tuple(
        Held("run-1" if i == 0 else f"other-{i}", f"call{i}", 0.001) for i in range(holds)
    )
    return Shortfall(why, usd, 0.04, 0.0, limit, None, named)


def test_a_refusal_for_the_budget_names_the_holds_the_wait_and_the_fix() -> None:
    plan = timed_plan(60.0)
    text = http_gate.shortfall_text(shortfall("held", holds=2), 3.4, plan, own=False)
    assert "call0 in this run $0.0010" in text and "call1 in other-1 $0.0010" in text
    assert "waited 3s for them to finish" in text and "reserve_output_tokens" in text
    on_itself = http_gate.shortfall_text(shortfall("held"), 3.4, plan, own=True)
    assert "waiting on itself" in on_itself and "reserve_output_tokens" not in on_itself
    left = http_gate.shortfall_text(shortfall("left"), 0.0, plan, own=False)
    assert "can never give its hold back" in left and "waited" not in left
    spent = http_gate.shortfall_text(shortfall("spent"), 0.0, plan, own=False)
    assert "waited" not in spent and "reserve_output_tokens" in spent
    too_big = http_gate.shortfall_text(shortfall("spent", usd=0.5), 0.0, plan, own=False)
    assert "could cost up to" not in too_big
    assert too_big == too_big_text(0.5, 0.05, plan.reserve_output_tokens, 0)


@pytest.mark.parametrize(("holds", "more"), [(4, None), (5, None), (6, 1), (8, 3), (10, 5)])
def test_a_refusal_names_five_holds_and_counts_the_rest(holds: int, more: int | None) -> None:
    text = http_gate.shortfall_text(shortfall("spent", holds=holds), 0.0, timed_plan(60.0), True)
    assert (f"and {more} more" in text) is (more is not None)
    assert "and 0 more" not in text
    assert text.count(" in other-") + text.count(" in this run ") == min(holds, 5)


def test_a_hold_that_was_left_by_an_ended_run_says_so() -> None:
    left = Held("run-9", "chat", 0.002, ended=True)
    assert http_gate.hold_text(left, "run-1") == (
        "chat in run-9 $0.0020, left by run-9, which ended while still holding"
    )
    assert http_gate.hold_text(Held("run-1", "", 0.001), "run-1") == "a call in this run $0.0010"


def test_a_request_to_the_mcp_transports_own_endpoint_is_left_to_the_mcp_gate(
    gated: None,
) -> None:
    sink, _ = install(web_plan())
    url = "https://mcp.acme/rpc"
    token = http_gate.MCP_TRANSPORT.set(http_gate.endpoint_of(httpx2.URL(url)))
    try:
        # A write to a host that is not listed would be refused as a web write if decided here.
        assert httpx2.Client(transport=counted()[1]).post(url, json={}).status_code == 200
    finally:
        http_gate.MCP_TRANSPORT.reset(token)
    assert sink.lines == []
    with pytest.raises(ScrimmageRefused):
        httpx2.Client(transport=counted()[1]).post(url, json={})


def test_a_call_with_no_hold_of_its_own_does_not_wait_on_itself() -> None:
    # spent 3.2431 and a hold of 0.7760 do not fit in 4, and the run holds nothing
    short = Shortfall("spent", 0.776, 3.2431, 0.0, 4.0)
    assert http_gate.waits_on_itself(short, "r") is False


def test_a_refusal_with_too_little_left_names_the_numbers_and_the_fix() -> None:
    short = Shortfall("spent", 0.776, 3.2431, 0.0, 4.0)
    text = http_gate.shortfall_text(short, 0.0, timed_plan(60.0), own=False)
    assert "less than one call's hold" in text
    assert "$3.2431 is spent of $4" in text and "$0.7569 is left" in text
    assert "hold is $0.7760" in text and "max_cost_usd" in text and "max_reply_tokens" in text
    assert "own calls" not in text and "waiting on itself" not in text


@pytest.mark.parametrize("holder", ["r", "other", None])
def test_money_spent_alone_ruling_out_the_call_beats_any_hold_in_the_text(
    holder: str | None,
) -> None:
    held = (Held(holder, "a", 0.01),) if holder else ()
    short = Shortfall("held", 0.776, 3.2431, 0.01 if holder else 0.0, 4.0, 1, held)
    assert http_gate.waits_on_itself(short, "r") is False
    text = http_gate.shortfall_text(short, 3.0, timed_plan(60.0), own=False)
    assert "less than one call's hold" in text and "$0.7569 is left" in text
    assert "waiting on itself" not in text and "parallel" not in text and "waited" not in text
    assert "reserve_output_tokens" in text
    asked = http_gate.shortfall_text(short, 3.0, timed_plan(60.0), own=False, asked=100)
    assert "the request's max_tokens (100)" in asked and "reserve_output_tokens" not in asked


def test_a_call_that_fits_on_spent_money_but_is_blocked_by_holds_keeps_the_holds_text() -> None:
    mine = (Held("r", "a", 0.8),)
    short = Shortfall("held", 0.776, 2.5, 0.8, 4.0, 1, mine)
    assert http_gate.waits_on_itself(short, "r") is True
    text = http_gate.shortfall_text(short, 3.0, timed_plan(60.0), own=True)
    assert "waiting on itself" in text and "less than one call's hold" not in text
