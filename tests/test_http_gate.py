"""Which web requests and model calls get a fault, a mock, the real thing or a refusal."""

import asyncio
import gc
import gzip
import io
import json
import threading
import time
import tomllib
import types
import zlib
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

import httpx2
import openai
import pytest

from scrimmage import http_gate, state
from scrimmage.budget import ASK_MAX_S, Held, Ledger, Shortfall, too_big_text
from scrimmage.client import ControlClient
from scrimmage.config import Fault, Mock, ModelHost
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from scrimmage.provider_openai import Rates
from scrimmage.providers.impl.openai import OpenAI
from scrimmage.runner import STOP_TEST, real_error

URL = "https://api.openai.com/v1/chat/completions"
EMBEDDINGS = "https://api.openai.com/v1/embeddings"
GATEWAY = "https://gateway.acme.internal/v1/chat/completions"
BODY = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}
REPLY = {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
SECRET = "sk-proj-" + "a" * 30
ALWAYS_429 = Fault("model", "status 429", "always")

Handler = Callable[[httpx2.Request], httpx2.Response]


class Sink:
    """Keeps what the gate would send to the runner."""

    def __init__(self) -> None:
        self.lines: list[dict[str, object]] = []
        self.keeps: list[bool] = []
        self.blobs: dict[str, bytes] = {}
        self.settles: list[tuple[int, float]] = []
        self.notices: list[dict[str, object]] = []

    def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
        # Kept apart so that it does not shift the lines a test reads by position.
        if line.get("notice") == "newer_version":
            self.notices.append(line)
            return True
        self.lines.append(line)
        self.keeps.append(keep)
        return True

    def put_blob(self, sha: str, data: bytes) -> bool:
        self.blobs[sha] = data
        return True

    def put_settle(self, reservation: int, usd: float) -> None:
        self.settles.append((reservation, usd))


class Budget:
    """Stands in for the runner's budget, optionally a slow one."""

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


class BlockedBudget(Budget):
    """A budget that answers only once the test allows it."""

    def __init__(self) -> None:
        super().__init__(limit=100.0)
        self.asked = threading.Event()
        self.may_answer = threading.Event()
        self.was_allowed = False

    def reserve(self, *args: Any, **kwargs: Any) -> int | Shortfall:
        self.asked.set()
        self.was_allowed = self.may_answer.wait(30)
        return super().reserve(*args, **kwargs)


def make_plan(
    faults: tuple[Fault, ...] = (),
    budget: float | None = None,
    time_limit_s: float = 60.0,
    mocks: tuple[Mock, ...] = (),
    **kw: Any,
) -> Plan:
    return Plan(
        "run-1", "t", "row", mocks, faults, (), (), time_limit_s, budget_usd=budget,
        **{"model_hosts": (ModelHost("gateway.acme.internal", "openai"),), **kw},
    )  # fmt: skip


@pytest.fixture
def gated() -> Iterator[None]:
    """Ends the run a test started."""
    yield
    state.install(None)


def install(
    plan: Plan, client: Any = None, library: Any = httpx2, stops: list[str] | None = None
) -> tuple[Sink, http_gate.Context]:
    """Start a run in this process and gate the library. stops gets why a program was stopped."""
    sink = Sink()
    run = state.RunState(plan, sink, [])
    state.install(run)
    stop = (stops if stops is not None else []).append
    context = http_gate.Context(run, client or Budget(), sink, stop)
    http_gate.patch(library, context)
    return sink, context


class Server:
    """Gives every request the same reply and keeps the requests that reached it."""

    def __init__(self, body: bytes = b"real", headers: dict[str, str] | None = None) -> None:
        self.body = body
        self.headers = headers
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return httpx2.Response(200, content=self.body, headers=self.headers)


def answer(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json=REPLY)


def client(handler: Handler = answer) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handler), follow_redirects=True)


def async_client(handler: Handler = answer) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler), follow_redirects=True)


def post_sync(handler: Handler, url: str = URL) -> httpx2.Response:
    return client(handler).post(url, json=BODY)


def post_async(handler: Handler, url: str = URL) -> httpx2.Response:
    async def post() -> httpx2.Response:
        async with async_client(handler) as c:
            return await c.post(url, json=BODY)

    return asyncio.run(post())


Post = Callable[..., httpx2.Response]
# The sync and the async gate are separate code.
sync_and_async = pytest.mark.parametrize("post", [post_sync, post_async])


async def until_set(event: threading.Event) -> None:
    while not event.is_set():
        await asyncio.sleep(0.01)


# Which requests are model calls, and which are refused.


@sync_and_async
def test_without_a_run_the_gate_passes_the_request_through(gated: None, post: Post) -> None:
    sink, _ = install(make_plan())
    state.install(None)
    server = Server()
    assert post(server, "https://orders.acme.internal/refunds").content == b"real"
    assert len(server.requests) == 1
    assert sink.lines == []
    assert sink.notices == []


@sync_and_async
@pytest.mark.parametrize("path", ["/refunds", "/v1/chat/completions"])
def test_a_write_to_a_host_that_is_not_a_model_host_is_refused(
    gated: None, post: Post, path: str
) -> None:
    sink, _ = install(make_plan())
    server = Server()
    with pytest.raises(ScrimmageRefused, match=f"POST {path}"):
        post(server, f"https://orders.acme.internal{path}")
    assert server.requests == []
    assert sink.lines[0]["call"] == "http:orders.acme.internal"
    assert sink.lines[0]["reason"] == "web_write"


@pytest.mark.parametrize("url", ["https://api.openai.com/v1/files", URL])
def test_a_read_on_a_model_host_runs_and_is_not_a_model_call(gated: None, url: str) -> None:
    sink, _ = install(make_plan())
    assert client().get(url).status_code == 200
    line = sink.lines[0]
    assert (line["call"], line["action"], line["method"]) == ("http:api.openai.com", "real", "GET")


def test_a_refused_request_does_not_keep_its_body_in_memory(gated: None) -> None:
    """A past bug. A reference cycle in the error kept the body's buffer open."""
    install(make_plan())
    gc.collect()
    gc.disable()
    try:
        buffer = io.BytesIO(b"{}")
        body = cast(Any, buffer.getbuffer())
        refused = False
        try:  # pytest.raises keeps the error, which could be a cycle of its own
            client().post("https://orders.acme.internal/refunds", content=body)
        except ScrimmageRefused:
            refused = True
        del body
        assert refused
        buffer.close()  # raises BufferError if anything still holds the body
    finally:
        gc.enable()


def test_a_library_patched_twice_records_a_call_once(gated: None) -> None:
    sink, context = install(make_plan())
    http_gate.patch(httpx2, context)
    client().post(URL, json=BODY)
    assert len(sink.lines) == 1


@pytest.mark.parametrize(
    "content",
    [gzip.compress(b'{"tools": []}', mtime=0), b"", iter([b'{"tools": []}'])],
    ids=["compressed", "empty", "streamed"],
)
def test_a_chat_body_the_gate_cannot_read_is_refused(gated: None, content: Any) -> None:
    sink, _ = install(make_plan())
    server = Server()
    with pytest.raises(ScrimmageRefused, match="cannot read"):
        client(server).post(URL, content=content)
    assert server.requests == []
    assert sink.lines[0]["reason"] == "unreadable_body"
    assert sink.lines[0]["by_config"] is True


def test_an_async_model_call_outside_asyncio_is_refused(gated: None) -> None:
    sink, _ = install(make_plan())
    c = async_client()
    attempt = c._send_single_request(c.build_request("POST", URL, json=BODY))  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ScrimmageRefused, match="outside asyncio"):
        attempt.send(None)  # runs it by hand, as a loop other than asyncio would
    assert sink.lines[0]["reason"] == "unsupported_loop"
    assert sink.lines[0]["by_config"] is True


def test_an_async_web_read_outside_asyncio_still_runs(gated: None) -> None:
    sink, _ = install(make_plan())
    c = async_client()
    attempt = c._send_single_request(c.build_request("GET", "https://x.acme/stock"))  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(StopIteration):  # it finished without waiting
        attempt.send(None)
    assert sink.lines[0]["action"] == "real"


def test_a_request_the_mcp_gate_already_decided_is_left_alone(gated: None) -> None:
    sink, _ = install(make_plan())
    url = "https://mcp.acme/rpc"
    token = http_gate.MCP_TRANSPORT.set(http_gate.endpoint_of(httpx2.URL(url)))
    try:
        assert client().post(url, json={}).status_code == 200
    finally:
        http_gate.MCP_TRANSPORT.reset(token)
    assert sink.lines == []
    with pytest.raises(ScrimmageRefused):
        client().post(url, json={})


def test_a_client_whose_transport_cannot_be_looked_up_is_not_in_process() -> None:
    """A request inside this process skips the gate, so an unknown client must not count as one."""

    class Broken:
        def _transport_for_url(self, url: object) -> object:
            raise RuntimeError("a library this version does not know")

    request = httpx2.Request("GET", "https://api.acme.internal/orders/1")
    assert http_gate.in_process(Broken(), request) is False
    assert http_gate.in_process(object(), request) is False
    assert http_gate.in_process(httpx2.Client(), request) is False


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


# Faults on model calls.


@sync_and_async
def test_a_fault_fires_on_the_first_call_only(gated: None, post: Post) -> None:
    sink, _ = install(make_plan((Fault("model", "status 429", "first 1"),)))
    server = Server()
    assert [post(server).status_code for _ in range(2)] == [429, 200]
    assert len(server.requests) == 1
    assert [line["action"] for line in sink.lines] == ["fault", "real"]


def test_a_timeout_fault_on_the_async_path_is_httpx2s_own(gated: None) -> None:
    install(make_plan((Fault("model", "timeout", "always"),)))
    with pytest.raises(httpx2.ReadTimeout):
        post_async(answer)


def test_a_request_sent_again_is_decided_again(gated: None) -> None:
    install(make_plan((ALWAYS_429,)))
    c = client()
    request = c.build_request("POST", URL, json=BODY)
    assert [c.send(request).status_code for _ in range(3)] == [429, 429, 429]


def test_the_openai_library_reads_an_injected_error(gated: None) -> None:
    install(make_plan((ALWAYS_429,)))
    api = openai.OpenAI(api_key="test", max_retries=0, http_client=client())
    with pytest.raises(openai.RateLimitError) as caught:
        api.chat.completions.create(model="gpt-4o-mini", messages=[])
    assert caught.value.code == "rate_limit_exceeded"
    assert "Rate limit reached" in caught.value.message
    assert caught.value.response.elapsed.total_seconds() == 0


def post_attempt(body: dict[str, Any], attempt: int) -> int:
    """Send one attempt of a request, numbered as the openai library does, and return its status."""
    headers = {"x-stainless-retry-count": str(attempt)}
    return client().post(URL, json=body, headers=headers).status_code


def test_a_retry_counts_as_the_request_it_repeats(gated: None) -> None:
    install(make_plan((Fault("model", "status 429", "requests 1"),)))
    first, second = BODY, {**BODY, "messages": []}
    assert [post_attempt(first, 0), post_attempt(second, 0)] == [429, 200]
    assert [post_attempt(first, 1), post_attempt(second, 1)] == [429, 200]


def test_the_same_request_from_two_threads_counts_as_two(gated: None) -> None:
    install(make_plan((Fault("model", "status 429", "requests 1"),)))
    with ThreadPoolExecutor(1) as one, ThreadPoolExecutor(1) as two:
        statuses = [
            thread.submit(post_attempt, BODY, attempt).result()
            for attempt in (0, 1)
            for thread in (one, two)
        ]
    assert statuses == [429, 200, 429, 200]


def test_a_negative_retry_header_counts_as_a_first_attempt(gated: None) -> None:
    sink, _ = install(make_plan())
    post_attempt(BODY, -1)
    assert sink.lines[0]["retry"] == 0


# Faults that name a model.

ON_GPT_4_1 = Fault("model", "status 429", "always", model="gpt-4.1")
ON_EMBEDDING = Fault("model:*/embeddings", "status 429", "always", model="main-embedding")


def test_the_gate_fires_on_the_named_model_and_sends_the_other(gated: None) -> None:
    sink, _ = install(make_plan((ON_GPT_4_1,)))
    server = Server()
    assert client(server).post(URL, json=BODY).status_code == 200
    assert client(server).post(URL, json={**BODY, "model": "gpt-4.1"}).status_code == 429
    assert len(server.requests) == 1
    assert [(line["model"], line["action"]) for line in sink.lines] == [
        ("gpt-4o-mini", "real"),
        ("gpt-4.1", "fault"),
    ]


def test_a_call_to_a_team_gateway_is_matched_by_the_name_it_sends(gated: None) -> None:
    sink, _ = install(make_plan((Fault("model", "status 429", "always", model="smart"),)))
    assert client().post(GATEWAY, json={**BODY, "model": "smart"}).status_code == 429
    assert (sink.lines[0]["call"], sink.lines[0]["model"]) == ("model:openai", "smart")


@pytest.mark.parametrize(
    "request_body",
    [
        {"content": gzip.compress(b'{"model": "main-embedding"}', mtime=0)},
        {"content": b"[1, 2]"},
        {"content": b""},
        {"json": {"input": "hi"}},
        {"json": {"model": "", "input": "hi"}},
        {"json": {"model": ["main-embedding"], "input": "hi"}},
        {"files": {"file": ("a.jsonl", b'{"model": "main-embedding"}')}},
    ],
    ids=["compressed", "not an object", "empty", "no model", "blank model", "list", "multipart"],
)
def test_a_call_with_no_readable_name_is_refused_and_never_sent(
    gated: None, request_body: dict[str, Any]
) -> None:
    sink, _ = install(make_plan((ON_EMBEDDING,)))
    server = Server()
    with pytest.raises(ScrimmageRefused, match="has no model name Scrimmage can read"):
        client(server).post(EMBEDDINGS, **request_body)
    assert server.requests == []
    assert sink.lines[0]["reason"] == "unreadable_model"
    assert sink.lines[0]["by_config"] is True
    assert "mistake" in sink.lines[0]


def test_a_streamed_body_is_refused_and_is_not_used_up(gated: None) -> None:
    sink, _ = install(make_plan((ON_EMBEDDING,)))
    chunk = b'{"model": "main-embedding", "input": "hi"}'
    body = iter([chunk])
    with pytest.raises(ScrimmageRefused, match="has no model name Scrimmage can read"):
        client().post(EMBEDDINGS, content=body)
    assert sink.lines[0]["reason"] == "unreadable_model"
    assert next(body) == chunk


def test_a_chat_body_with_no_name_is_refused_for_that_reason(gated: None) -> None:
    sink, _ = install(make_plan((ON_GPT_4_1,)))
    with pytest.raises(
        ScrimmageRefused, match=r'plain JSON with a model field.*needs a price, as "" under'
    ):
        client().post(URL, json={"messages": []})
    assert sink.lines[0]["reason"] == "unreadable_model"


def test_an_unreadable_embedding_runs_under_a_fault_on_chat(gated: None) -> None:
    sink, _ = install(make_plan((ON_GPT_4_1,)))
    assert client().post(EMBEDDINGS, content=gzip.compress(b"{}", mtime=0)).status_code == 200
    assert sink.lines[0]["action"] == "real"


def test_reading_the_name_leaves_every_byte_of_the_request_as_it_was(gated: None) -> None:
    install(make_plan((Fault("model", "status 429", "first 1", model="gpt-4.1"),)))
    # Any rewrite of the JSON would change this spacing, key order or escape.
    content = b'{ "stream":false,\n  "messages" : [],\t"m\\u006fdel2": 1, "model":"gpt-4.1"  }'
    headers = {"x-odd-header": "Kept As Sent", "content-type": "application/json"}
    request = httpx2.Request("POST", URL, content=content, headers=headers)
    headers_before = list(request.headers.raw)
    server = Server()
    assert client(server).post(URL, json={**BODY, "model": "gpt-4.1"}).status_code == 429
    client(server).send(request)
    [sent] = server.requests
    assert sent.content == content
    assert sent.headers.raw == headers_before


# What a model call costs, and the budget.


def test_the_agent_gets_the_reply_as_sent_and_its_cost_is_settled(gated: None) -> None:
    sink, _ = install(make_plan(budget=1.0), Budget(limit=1.0))
    assert client().post(URL, json=BODY).json() == REPLY
    [line] = sink.lines
    assert line["status"] == 200
    assert line["model"] == "gpt-4o-mini"
    assert line["tokens"] == {"input": 10, "output": 5, "cached": 0}
    assert line["cost_estimated"] is False
    # 10 tokens in and 5 out at the price of gpt-4o-mini
    assert line["cost_usd"] == pytest.approx(0.0000045)
    assert sink.settles == [(1, pytest.approx(0.0000045))]


def test_an_unreachable_control_server_refuses_the_call(gated: None) -> None:
    sink, _ = install(make_plan(budget=1.0), ControlClient("http://127.0.0.1:9", "t" * 64))
    server = Server()
    with pytest.raises(ScrimmageRefused, match="could not be checked"):
        client(server).post(URL, json=BODY)
    assert server.requests == []
    assert sink.lines[0]["reason"] == "control_unreachable"


@sync_and_async
def test_a_call_that_never_connects_gives_its_reservation_back(gated: None, post: Post) -> None:
    def refuse_connection(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    sink, _ = install(make_plan(budget=1.0), Budget(limit=1.0))
    with pytest.raises(httpx2.ConnectError):
        post(refuse_connection)
    assert str(sink.lines[0]["error"]).startswith("ConnectError")
    assert sink.settles == [(1, 0.0)]


def test_a_call_that_was_sent_but_got_no_reply_is_charged_its_input(gated: None) -> None:
    def time_out(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    sink, _ = install(make_plan(budget=1.0), Budget(limit=1.0))
    with pytest.raises(httpx2.ReadTimeout):
        client(time_out).post(URL, json=BODY)
    assert sink.settles[0][1] > 0
    assert sink.lines[0]["cost_estimated"] is True


def test_a_reservation_uses_max_tokens_or_the_default(gated: None) -> None:
    budget = Budget(limit=1000.0)
    install(make_plan(budget=1000.0, reserve_output_tokens=1000), budget)
    client().post(URL, json={**BODY, "max_tokens": 1})
    small = budget.ledger.reserved
    assert 0 < small < 0.0001
    client().post(URL, json=BODY)
    # 1000 output tokens at $0.60 a million are $0.0006.
    assert budget.ledger.reserved - small == pytest.approx(0.0006, abs=0.00002)


def test_an_absurd_max_tokens_does_not_break_the_call(gated: None) -> None:
    install(make_plan(budget=1000.0), Budget(limit=1000.0))
    assert client().post(URL, json={**BODY, "max_tokens": 10**400}).status_code == 200


@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": 9},
        {"prompt_tokens": "9", "completion_tokens": 1},
        {"prompt_tokens": -5, "completion_tokens": 1},
        {"prompt_tokens": 10**400, "completion_tokens": 1},
        {"prompt_tokens": True, "completion_tokens": 1},
    ],
    ids=["missing", "text", "negative", "huge", "boolean"],
)
def test_counts_that_make_no_sense_are_estimated(gated: None, usage: dict[str, object]) -> None:
    sink, _ = install(make_plan())
    server = Server(json.dumps({"usage": usage}).encode())
    assert client(server).post(URL, json=BODY).status_code == 200
    line = sink.lines[0]
    assert line["cost_estimated"] is True
    assert cast(float, line["cost_usd"]) >= 0


def test_a_failure_in_the_cost_code_never_reaches_the_agent(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(body: bytes) -> None:
        raise ArithmeticError

    sink, _ = install(make_plan())
    monkeypatch.setattr(OpenAI, "usage", staticmethod(fail))
    assert client().post(URL, json=BODY).status_code == 200
    assert sink.lines[0]["cost_usd"] is None


def test_with_no_price_the_cost_is_null_not_zero(gated: None) -> None:
    sink, _ = install(make_plan())
    client().post(URL, json={**BODY, "model": "acme-llama-70b"})
    assert sink.lines[0]["cost_usd"] is None
    assert sink.lines[0]["cost_estimated"] is False


@pytest.mark.parametrize(
    ("path", "model", "label"),
    [
        ("responses/input_tokens", "gpt-4o-mini", "model:openai/input_tokens"),
        ("moderations", "omni-moderation-latest", "model:openai/moderations"),
    ],
    ids=["priced model", "model with no price"],
)
def test_a_free_model_read_costs_and_reserves_nothing(
    gated: None, path: str, model: str, label: str
) -> None:
    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0), budget)
    url = f"https://api.openai.com/v1/{path}"
    assert client().post(url, json={"model": model, "input": "hi"}).status_code == 200
    line = sink.lines[0]
    assert line["call"] == label
    assert (line["cost_usd"], line["cost_estimated"]) == (0.0, False)
    assert budget.ledger.reserved == 0.0


@pytest.mark.parametrize(
    "model", ["acme/llama-3.1", "arn:aws:bedrock:us-east-1:123456789012:" + "x" * 240]
)
def test_a_model_with_no_price_is_refused_with_a_price_line_to_paste(
    gated: None, model: str
) -> None:
    sink, _ = install(make_plan(budget=1.0), Budget(limit=1.0))
    with pytest.raises(ScrimmageRefused, match=f"no price for the model '{model[:14]}") as refused:
        client().post(URL, json={**BODY, "model": model})
    assert sink.lines[0]["reason"] == "no_price"
    price_line = str(refused.value).split("such as ")[1].split(" (dollars")[0]
    assert tomllib.loads(price_line) == {model: {"input": 0.15, "output": 0.60}}


def test_a_huge_model_name_cannot_forge_a_line_or_flood_the_message(gated: None) -> None:
    install(make_plan(budget=1.0))
    with pytest.raises(ScrimmageRefused) as refused:
        client().post(URL, json={**BODY, "model": "a\n\x1b[31m" + "x" * 200_000})
    message = str(refused.value)
    assert len(message) < 500
    assert "\n" not in message
    assert "\x1b" not in message
    assert "too long to show whole" in message
    assert "such as" not in message


@pytest.mark.parametrize("body", [{"messages": []}, {"model": 5}], ids=["missing", "not text"])
def test_a_call_with_no_name_is_told_to_send_one_or_price_the_empty_key(
    gated: None, body: dict[str, object]
) -> None:
    sink, _ = install(make_plan(budget=1.0))
    with pytest.raises(ScrimmageRefused) as refused:
        client().post(URL, json=body)
    message = str(refused.value)
    assert "this model call sends no model name" in message
    assert "send model on the call" in message
    assert 'as "" = {input = 0.15, output = 0.60}' in message
    assert "model ''" not in message
    assert (sink.lines[0]["reason"], sink.lines[0]["model"]) == ("no_price", "")


def test_the_empty_price_key_prices_a_call_with_no_name(gated: None) -> None:
    sink, _ = install(make_plan(budget=1.0, prices=(("", Rates(2.0, 8.0)),)))
    assert client().post(URL, json={"messages": []}).status_code == 200
    assert sink.lines[0]["action"] == "real"
    assert cast(float, sink.lines[0]["cost_usd"]) > 0


# Async calls that are cancelled while they reserve.


def test_an_async_call_does_not_block_the_loop_while_it_reserves(gated: None) -> None:
    budget = BlockedBudget()
    install(make_plan(budget=100.0), budget)

    async def allow_while_it_reserves() -> None:
        async with asyncio.timeout(60), async_client() as c:
            call = asyncio.create_task(c.post(URL, json=BODY))
            await until_set(budget.asked)
            budget.may_answer.set()
            await call

    asyncio.run(allow_while_it_reserves())
    assert budget.was_allowed  # a blocked loop could not have allowed it


def test_a_task_cancelled_while_it_reserves_gives_the_reservation_back(gated: None) -> None:
    budget = BlockedBudget()
    sink, _ = install(make_plan(budget=100.0), budget)

    async def cancel_while_it_reserves() -> None:
        try:
            async with asyncio.timeout(5), async_client() as c:
                call = asyncio.create_task(c.post(URL, json=BODY))
                await until_set(budget.asked)
                call.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await call
        finally:
            budget.may_answer.set()  # the thread gets a reservation nobody will use

    asyncio.run(cancel_while_it_reserves())
    assert sink.settles == [(1, 0.0)]
    [line] = sink.lines
    assert str(line["error"]).startswith("CancelledError")
    assert real_error(line) is None  # a cancel is not a failure of the provider


def test_a_task_cancelled_just_after_it_reserved_gives_the_reservation_back(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def finish_then_cancel(work: Callable[[], object]) -> None:
        work()
        raise asyncio.CancelledError

    sink, _ = install(make_plan(budget=100.0), Budget(limit=100.0))
    monkeypatch.setattr(asyncio, "to_thread", finish_then_cancel)
    with pytest.raises(asyncio.CancelledError):
        post_async(answer)
    assert sink.settles == [(1, 0.0)]
    [line] = sink.lines
    assert str(line["error"]).startswith("CancelledError")


def test_work_that_starts_after_the_cancel_reserves_nothing(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    late_work: list[Callable[[], object]] = []

    async def cancel_first(work: Callable[[], object]) -> None:
        late_work.append(work)
        raise asyncio.CancelledError

    budget = Budget(limit=100.0)
    sink, _ = install(make_plan(budget=100.0), budget)
    monkeypatch.setattr(asyncio, "to_thread", cancel_first)
    with pytest.raises(asyncio.CancelledError):
        post_async(answer)
    [work] = late_work
    assert isinstance(work(), http_gate.Pause)
    assert len(sink.lines) == 1
    assert sink.settles == []
    assert budget.ledger.reserved == 0.0


def test_tasks_cancelled_before_a_thread_took_them_keep_their_lines(gated: None) -> None:
    budget = BlockedBudget()
    sink, _ = install(make_plan(budget=100.0), budget)

    async def cancel_five_on_one_thread() -> None:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        try:
            async with asyncio.timeout(30), async_client() as c:
                calls = [asyncio.create_task(c.post(URL, json=BODY)) for _ in range(5)]
                await until_set(budget.asked)
                for call in calls:
                    call.cancel()
                await asyncio.gather(*calls, return_exceptions=True)
        finally:
            budget.may_answer.set()

    asyncio.run(cancel_five_on_one_thread())
    assert len(sink.lines) == 5
    assert all(str(line["error"]).startswith("CancelledError") for line in sink.lines)
    assert {line["cost_usd"] for line in sink.lines} == {0.0}
    assert sink.settles == [(1, 0.0)]  # only the call that reached the thread reserved


# Replies that arrive in pieces.


class Pieces(httpx2.SyncByteStream, httpx2.AsyncByteStream):
    """A reply that arrives in pieces, then ends or fails."""

    def __init__(self, *pieces: bytes, error: Exception | None = None) -> None:
        self.pieces = pieces
        self.error = error

    def __iter__(self) -> Iterator[bytes]:
        yield from self.pieces
        if self.error:
            raise self.error

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self:
            yield piece


STREAMED = b'{"usage": {"prompt_tokens": 3, "completion_tokens": 4}}'


def stream(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, stream=Pieces(STREAMED[:30], STREAMED[30:]))


def drop(request: httpx2.Request) -> httpx2.Response:
    error = httpx2.ReadError("connection lost")
    return httpx2.Response(200, stream=Pieces(b'{"partial":', error=error))


@sync_and_async
def test_a_reply_in_pieces_is_passed_on_unchanged_and_counted(gated: None, post: Post) -> None:
    sink, _ = install(make_plan())
    assert post(stream).content == STREAMED
    assert sink.lines[0]["tokens"] == {"input": 3, "output": 4, "cached": 0}
    assert "reply_incomplete" not in sink.lines[0]


def test_a_reply_the_agent_closes_early_still_records_the_call(gated: None) -> None:
    sink, _ = install(make_plan())
    with client(stream).stream("POST", URL, json=BODY):
        pass

    async def close_early() -> None:
        async with async_client(stream) as c, c.stream("POST", URL, json=BODY):
            pass

    asyncio.run(close_early())
    assert [line["reply_incomplete"] for line in sink.lines] == [True, True]


@sync_and_async
def test_a_connection_dropped_midway_is_recorded_and_still_reaches_the_agent(
    gated: None, post: Post
) -> None:
    sink, _ = install(make_plan())
    with pytest.raises(httpx2.ReadError, match="connection lost"):
        post(drop)
    line = sink.lines[0]
    assert line["error"] == "ReadError: connection lost"
    assert line["reply_incomplete"] is True
    assert real_error(line) == "model:openai failed with ReadError"


def test_at_exit_a_reply_never_read_is_recorded_and_settled(gated: None) -> None:
    sink, context = install(make_plan(budget=1.0), Budget(limit=1.0))
    c = client(stream)
    response = c.send(c.build_request("POST", URL, json=BODY), stream=True)
    assert sink.lines == []
    context.close_open()
    assert sink.lines[0]["reply_incomplete"] is True
    assert len(sink.settles) == 1
    run = state.current()
    assert run is not None
    assert run.open == set()
    response.close()
    assert len(sink.lines) == 1


@pytest.mark.parametrize(
    ("raw", "encoding", "body"),
    [
        (gzip.compress(b"hello", mtime=0), "gzip", b"hello"),
        (zlib.compress(b"hello"), "deflate", b"hello"),
        (b"hello", "", b"hello"),
        (b"not gzip", "gzip", b"not gzip"),
    ],
    ids=["gzip", "deflate", "plain", "broken"],
)
def test_a_compressed_reply_is_unpacked_when_it_can_be(
    raw: bytes, encoding: str, body: bytes
) -> None:
    assert http_gate.decoded(raw, encoding) == body


# Redirects.


def redirect_to(target: str, stream: Any = None) -> Handler:
    """Redirects the first URL to the target, which then answers."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url == URL:
            return httpx2.Response(307, headers={"location": target}, stream=stream)
        return answer(request)

    return handler


OFF_HOST = "http://localhost:9000/v1/chat/completions"


def test_a_redirect_to_a_named_gateway_is_followed(gated: None) -> None:
    sink, _ = install(make_plan(budget=100.0), Budget(limit=100.0))
    assert client(redirect_to(GATEWAY)).post(URL, json=BODY).status_code == 200
    assert [line["call"] for line in sink.lines] == ["model:openai", "model:openai"]
    assert len(sink.settles) == 2


def test_a_redirect_to_a_write_on_a_model_host_is_refused(gated: None) -> None:
    sink, _ = install(make_plan())
    with pytest.raises(ScrimmageRefused, match="/v1/fine_tuning/jobs"):
        client(redirect_to("/v1/fine_tuning/jobs")).post(URL, json=BODY)
    assert sink.lines[-1]["reason"] == "web_write"


@sync_and_async
def test_a_redirect_off_the_model_hosts_is_refused_and_named(gated: None, post: Post) -> None:
    sink, _ = install(make_plan(budget=1.0), Budget(limit=1.0))
    with pytest.raises(ScrimmageRefused, match="localhost, which is not a model host"):
        post(redirect_to(OFF_HOST))
    [line] = sink.lines
    assert (line["action"], line["reason"]) == ("refused", "redirect_off_host")
    assert line["by_config"] is True
    assert "localhost" in str(line["mistake"])
    assert cast(float, line["cost_usd"]) > 0
    assert line["cost_estimated"] is True
    assert sink.settles == [(1, line["cost_usd"])]


class FailingClose(Pieces):
    """A reply that fails when it is closed."""

    def close(self) -> None:
        raise OSError("dropped")

    async def aclose(self) -> None:
        raise OSError("dropped")


@sync_and_async
def test_a_failed_close_of_an_off_host_reply_still_refuses(gated: None, post: Post) -> None:
    sink, _ = install(make_plan(budget=1.0), Budget(limit=1.0))
    with pytest.raises(ScrimmageRefused, match="not a model host"):
        post(redirect_to(OFF_HOST, FailingClose()))
    assert sink.lines[-1]["reason"] == "redirect_off_host"
    assert len(sink.settles) == 1


class HangingClose(Pieces):
    """A reply whose first close never ends."""

    def __init__(self) -> None:
        super().__init__()
        self.closing = asyncio.Event()

    async def aclose(self) -> None:
        if not self.closing.is_set():
            self.closing.set()
            await asyncio.Event().wait()


def test_a_cancel_while_closing_an_off_host_reply_keeps_its_line_and_settlement(
    gated: None,
) -> None:
    sink, _ = install(make_plan(budget=1.0), Budget(limit=1.0))

    async def cancel_while_closing() -> None:
        reply = HangingClose()
        call = asyncio.create_task(async_client(redirect_to(OFF_HOST, reply)).post(URL, json=BODY))
        async with asyncio.timeout(5):
            await reply.closing.wait()
        call.cancel()
        await call

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancel_while_closing())
    line = sink.lines[-1]
    assert (line["action"], line["reason"]) == ("refused", "redirect_off_host")
    assert sink.settles == [(1, line["cost_usd"])]


def test_a_redirect_to_a_broken_address_keeps_its_line_and_httpx2_error(gated: None) -> None:
    sink, _ = install(make_plan(budget=1.0), Budget(limit=1.0))
    with pytest.raises(httpx2.RemoteProtocolError):
        client(redirect_to("http://exa mple:notaport/x")).post(URL, json=BODY)
    assert sink.lines[0]["status"] == 307
    assert len(sink.settles) == 1


# What the record says, and the secrets it leaves out.


def test_a_secret_in_the_path_or_the_body_never_reaches_the_record(gated: None) -> None:
    sink, _ = install(make_plan())
    url = f"https://api.openai.com/{SECRET}/chat/completions"
    client().post(url, json={**BODY, "model": SECRET})
    assert SECRET not in json.dumps(sink.lines)
    assert "[secret removed]" in str(sink.lines[0]["path"])
    assert sink.blobs
    assert SECRET.encode() not in b"".join(sink.blobs.values())


def test_a_query_string_never_reaches_the_record(gated: None) -> None:
    sink, _ = install(make_plan())
    with pytest.raises(ScrimmageRefused):
        client().post("https://api.openai.com/v1/fine_tuning/jobs?customer=ana", json={})
    assert sink.lines[0]["reason"] == "web_write"
    assert "customer" not in json.dumps(sink.lines)


def test_a_secret_never_reaches_the_agent_in_a_refusal(gated: None) -> None:
    install(make_plan(budget=1.0), Budget(limit=1.0))
    with pytest.raises(ScrimmageRefused) as refused:
        client().post(URL, json={**BODY, "model": SECRET})
    assert SECRET not in str(refused.value)


def test_a_secret_in_a_list_on_a_line_is_removed(gated: None) -> None:
    sink, _ = install(make_plan())
    tool = {"type": "function", "function": {"name": SECRET, "parameters": {}}}
    with pytest.raises(ScrimmageRefused):
        client().post(URL, json={**BODY, "tools": [tool]})
    assert sink.lines[0]["unseen_tools"] == ["[secret removed]"]


def test_a_huge_body_is_cut_and_its_true_size_recorded(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http_gate, "BLOB_CAP", 10)
    monkeypatch.setattr(state, "BLOB_CAP", 10)
    sink, _ = install(make_plan())
    response = client(stream).post(URL, content=json.dumps(BODY))
    assert response.content == STREAMED
    for name, size in (("args", len(json.dumps(BODY))), ("result", len(STREAMED))):
        entry = cast("dict[str, Any]", sink.lines[0][name])
        assert (entry["bytes"], entry["cut"]) == (size, True)
        assert len(sink.blobs[entry["sha256"]]) == 10


def test_an_item_with_no_room_is_marked_unsaved() -> None:
    class Full(Sink):
        def put_blob(self, sha: str, data: bytes) -> bool:
            return False

    assert state.blob(b"x", Full())["unsaved"] is True


def test_a_model_line_waits_for_room_rather_than_being_dropped(gated: None) -> None:
    sink, _ = install(make_plan())
    client().post(URL, json=BODY)
    assert sink.keeps == [True]


@pytest.mark.parametrize(
    ("path", "changed"),
    [
        ("/orders/1?page=2", False),
        ("/keys/sk-" + "a1b2c3d4" * 3, True),
        ("/keys/" + "AK" + "IA" + "ABCDEFGHIJKLMNOP", True),
    ],
    ids=["no secret", "api key", "aws key"],
)
def test_a_recording_says_when_a_secret_was_cut_from_the_path(path: str, changed: bool) -> None:
    request = httpx2.Request("GET", f"https://api.acme.internal{path}")
    recorded = http_gate.web_recorded(request, httpx2.Response(200, text="ok"), b"ok", "identity")
    assert "code" not in recorded
    assert recorded["path_changed"] is changed


def test_a_request_with_a_vault_token_is_never_recorded() -> None:
    headers = {"X-Vault-Token": "s.abc"}
    request = httpx2.Request("GET", "https://api.acme.internal/x", headers=headers)
    recorded = http_gate.web_recorded(request, httpx2.Response(200, text="ok"), b"ok", "identity")
    assert recorded["code"] == "credential"
    assert "Vault" in str(recorded["why"])


# Mocks and faults on web requests.


@pytest.mark.parametrize(("status", "states_length"), [(200, True), (204, False), (304, False)])
def test_a_mocked_web_request_is_answered_by_the_mock_and_never_sent(
    gated: None, status: int, states_length: bool
) -> None:
    mock = Mock("http:x.acme", None, None, "GET", "/stock", status=status, json={"n": 1})
    sink, _ = install(make_plan(mocks=(mock,)))
    server = Server()

    async def get_async() -> httpx2.Response:
        async with async_client(server) as c:
            return await c.get("https://x.acme/stock")

    for response in (client(server).get("https://x.acme/stock"), asyncio.run(get_async())):
        assert response.status_code == status
        assert response.json() == {"n": 1}
        assert ("content-length" in response.headers) is states_length
    assert server.requests == []
    assert [line["action"] for line in sink.lines] == ["mock", "mock"]


def test_a_mock_keeps_its_own_content_type_and_gets_one_only_for_a_body(gated: None) -> None:
    own_type = (("Content-Type", "a/b"),)
    mocks = (
        Mock("http:x.acme", None, None, "GET", "/own", json={}, headers=own_type),
        Mock("http:x.acme", None, None, "GET", "/json", json={}),
        Mock("http:x.acme", None, None, "GET", "/text", text="hi"),
        Mock("http:x.acme", None, None, "GET", "/empty", status=204),
    )
    install(make_plan(mocks=mocks))
    assert client().get("https://x.acme/own").headers["content-type"] == "a/b"
    assert client().get("https://x.acme/json").headers["content-type"] == "application/json"
    text = client().get("https://x.acme/text")
    assert text.headers["content-type"] == "text/plain; charset=utf-8"
    assert text.text == "hi"
    empty = client().get("https://x.acme/empty")
    assert (empty.status_code, empty.content) == (204, b"")
    assert "content-type" not in empty.headers


def test_a_request_that_misses_a_mock_records_how_it_differed(gated: None) -> None:
    mock = Mock("http:x.acme", None, None, "GET", "/stock/42")
    sink, _ = install(make_plan(mocks=(mock,)))
    client().get("https://x.acme/stock/SKU-42")
    with pytest.raises(ScrimmageRefused):
        client().post("https://x.acme/stock/42", json={})
    read, write = sink.lines
    assert read["action"] == "real"
    miss = cast("dict[str, Any]", read["mock_miss"])
    assert (miss["reason"], miss["method"], miss["path"]) == ("request", "GET", "/stock/SKU-42")
    assert (miss["nearest"]["path"], miss["nearest"]["differs"]) == ("/stock/42", ["path"])
    assert write["action"] == "refused"
    assert cast("dict[str, Any]", write["mock_miss"])["nearest"]["differs"] == ["method"]


def test_the_line_of_a_changed_mock_records_the_mocks_own_body(gated: None) -> None:
    mock = Mock("http:x.acme", None, None, "GET", "/note", text="hello")
    fault = Fault("http:x.acme", "append", "always", text="!!")
    sink, _ = install(make_plan((fault,), mocks=(mock,)))
    server = Server()
    assert client(server).get("https://x.acme/note").text == "hello!!"
    assert server.requests == []
    assert sink.lines[0]["action"] == "fault"
    assert cast("dict[str, Any]", sink.lines[0]["result"])["bytes"] == len("hello")


@pytest.mark.parametrize("stated_length", [True, False])
@pytest.mark.parametrize(("size", "changed"), [(10, True), (12, False)], ids=["at", "over"])
def test_a_reply_is_changed_up_to_the_cap_and_left_whole_over_it(
    gated: None, monkeypatch: pytest.MonkeyPatch, size: int, changed: bool, stated_length: bool
) -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        headers = {"content-type": "text/plain"}
        if stated_length:
            headers["content-length"] = str(size)
        return httpx2.Response(200, headers=headers, stream=Pieces(*[b"x"] * size))

    monkeypatch.setattr(http_gate, "WEB_CAP", 10)
    sink, _ = install(make_plan((Fault("http:x.acme", "append", "always", text="!"),)))
    response = client(respond).get("https://x.acme/stock")
    assert response.text == "x" * size + ("!" if changed else "")
    assert ("changed" in sink.lines[0]) is changed
    assert ("unchanged" in sink.lines[0]) is not changed


# Versions of the library the gate does not know.


class NoSend:
    pass


class UnreadableSend:
    _send_single_request = 1


class ChangedSend:
    def _send_single_request(self, request: object, extra: object) -> None: ...


CLIENTS = {"Client": httpx2.Client, "AsyncClient": httpx2.AsyncClient}
STREAMS = {"SyncByteStream": httpx2.SyncByteStream, "AsyncByteStream": httpx2.AsyncByteStream}


@pytest.mark.parametrize(
    "parts",
    [
        {},
        {**CLIENTS, **STREAMS, "AsyncClient": NoSend},
        {**CLIENTS, **STREAMS, "Client": ChangedSend},
        {**CLIENTS, **STREAMS, "Client": UnreadableSend},
        {**CLIENTS, "SyncByteStream": httpx2.SyncByteStream},
    ],
    ids=["nothing", "async gone", "sync changed", "sync unreadable", "no async stream type"],
)
def test_a_library_the_gate_cannot_replace_stops_the_program(
    gated: None, parts: dict[str, object]
) -> None:
    stops: list[str] = []
    sink, _ = install(make_plan(), library=types.SimpleNamespace(**parts), stops=stops)
    assert sink.lines[0]["notice"] == "structure"
    [stop] = stops
    assert "the program is stopped" in stop


def test_a_library_missing_only_what_faults_need_drops_faults_but_keeps_refusing(
    gated: None,
) -> None:
    stops: list[str] = []
    library = types.SimpleNamespace(**CLIENTS, **STREAMS)
    sink, _ = install(make_plan((ALWAYS_429,)), library=library, stops=stops)
    assert stops == []
    assert "those do not" in str(sink.lines[0]["message"])
    assert sink.notices == []  # a version it cannot read is not a newer one
    assert client().post(URL, json=BODY).status_code == 200
    with pytest.raises(ScrimmageRefused):
        client().post("https://api.openai.com/v1/fine_tuning/jobs", json={})


def test_a_newer_version_passes_with_a_warning(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(httpx2, "__version__", "2.99.0")
    sink, _ = install(make_plan())
    assert sink.notices[0]["notice"] == "newer_version"
    assert client().post(URL, json=BODY).status_code == 200


# How long a call waits for the budget, and what a refusal says.


@pytest.mark.parametrize(
    ("limit", "elapsed", "own", "waits"),
    [
        (100.0, 0.0, True, 30.0),  # the longest wait on its own run
        (100.0, 90.0, True, 5.0),  # half of the time left
        (100.0, 120.0, True, 0.0),
        (100.0, 0.0, False, 90.0),  # other runs, up to 10 seconds before the limit
        (20.0, 0.0, False, 18.0),  # or up to a tenth of a short limit
        (100.0, 95.0, False, 0.0),
    ],
)
def test_the_wait_for_the_budget_is_short_on_itself_and_long_on_other_runs(
    limit: float, elapsed: float, own: bool, waits: float
) -> None:
    assert http_gate.budget_wait(make_plan(time_limit_s=limit), elapsed, own=own) == waits


@pytest.mark.parametrize(
    ("hint", "step"),
    [
        (None, http_gate.WAIT_STEP_S),
        (1.0, 1.0),
        (ASK_MAX_S, ASK_MAX_S),
        (ASK_MAX_S + 1, http_gate.WAIT_STEP_S),
        (0.0, http_gate.WAIT_STEP_S),
        (float("nan"), http_gate.WAIT_STEP_S),
    ],
)
def test_a_held_call_asks_again_after_half_the_hint_and_up_to_all_of_it(
    monkeypatch: pytest.MonkeyPatch, hint: float | None, step: float
) -> None:
    shortest = types.SimpleNamespace(uniform=lambda low, high: low)
    monkeypatch.setattr(http_gate, "JITTER", shortest)
    assert http_gate.next_ask_s(hint) == step / 2
    longest = types.SimpleNamespace(uniform=lambda low, high: high)
    monkeypatch.setattr(http_gate, "JITTER", longest)
    assert http_gate.next_ask_s(hint) == step


def test_a_call_waits_on_itself_when_its_own_and_ended_holds_leave_no_room() -> None:
    holds = (
        Held("run-1", "a", 1.0),
        Held("other", "b", 2.0),
        Held("ended", "c", 1.0, ended=True),
    )
    # Spent 1, ended 1, its own 1 and this call 1 make 4. The other run's hold does not count.
    too_small = Shortfall("held", 1.0, 1.0, 4.0, limit=3.0, holds=holds)
    assert http_gate.waits_on_itself(too_small, "run-1") is True
    enough = Shortfall("held", 1.0, 1.0, 4.0, limit=4.0, holds=holds)
    assert http_gate.waits_on_itself(enough, "run-1") is False


def shortfall(why: str, holds: int = 0, usd: float = 0.01) -> Shortfall:
    """A budget of $0.05 with $0.04 spent. The first hold is this run's, the rest are not."""
    runs = ["run-1", *(f"other-{i}" for i in range(1, holds))][:holds]
    named = tuple(Held(run, f"call{i}", 0.001) for i, run in enumerate(runs))
    return Shortfall(why, usd, spent=0.04, held=0.0, limit=0.05, holds=named)


def refusal_text(short: Shortfall, waited: float = 0.0, own: bool = False, asked: int = 0) -> str:
    return http_gate.shortfall_text(short, waited, make_plan(), own, asked)


def test_a_refusal_for_the_budget_names_the_holds_the_wait_and_the_fix() -> None:
    held = refusal_text(shortfall("held", holds=2), waited=3.4)
    assert "call0 in this run $0.0010" in held
    assert "call1 in other-1 $0.0010" in held
    assert "waited 3s for them to finish" in held
    assert "reserve_output_tokens" in held

    on_itself = refusal_text(shortfall("held"), waited=3.4, own=True)
    assert "waiting on itself" in on_itself
    assert "reserve_output_tokens" not in on_itself
    assert "less than one call's hold" not in on_itself

    left = refusal_text(shortfall("left"))
    assert "can never give its hold back" in left
    assert "waited" not in left

    spent = refusal_text(shortfall("spent"))
    assert "reserve_output_tokens" in spent
    assert "waited" not in spent

    too_big = refusal_text(shortfall("spent", usd=0.5))
    assert too_big == too_big_text(0.5, 0.05, make_plan().reserve_output_tokens)


@pytest.mark.parametrize("hold", [None, Held("run-1", "a", 0.01)], ids=["no hold", "own hold"])
def test_a_refusal_with_too_little_left_names_the_numbers_and_not_the_holds(
    hold: Held | None,
) -> None:
    holds = (hold,) if hold else ()
    short = Shortfall("held", usd=0.776, spent=3.2431, held=0.01, limit=4.0, holds=holds)
    assert http_gate.waits_on_itself(short, "run-1") is False

    text = refusal_text(short, waited=3.0)
    assert "less than one call's hold" in text
    assert "$3.2431 is spent of $4" in text
    assert "$0.7569 is left" in text
    assert "hold is $0.7760" in text
    assert "max_cost_usd" in text
    assert "max_reply_tokens" in text
    assert "reserve_output_tokens" in text
    for wrong_advice in ("own calls", "waiting on itself", "parallel", "waited"):
        assert wrong_advice not in text

    asked = refusal_text(short, waited=3.0, asked=100)
    assert "the request's max_tokens (100)" in asked
    assert "reserve_output_tokens" not in asked


@pytest.mark.parametrize(("holds", "more"), [(5, False), (6, True)])
def test_a_refusal_names_five_holds_and_counts_the_rest(holds: int, more: bool) -> None:
    text = refusal_text(shortfall("spent", holds=holds), own=True)
    assert text.count(" in other-") + text.count(" in this run ") == 5
    assert ("and 1 more" in text) is more
    assert "and 0 more" not in text


def test_a_hold_that_was_left_by_an_ended_run_says_so() -> None:
    left = Held("run-9", "chat", 0.002, ended=True)
    assert http_gate.hold_text(left, "run-1") == (
        "chat in run-9 $0.0020, left by run-9, which ended while still holding"
    )
    assert http_gate.hold_text(Held("run-1", "", 0.001), "run-1") == "a call in this run $0.0010"
