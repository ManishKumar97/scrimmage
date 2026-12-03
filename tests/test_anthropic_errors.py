"""The faults that need no real reply, on an Anthropic call: a status and a body that does not
parse, and the fault that never can be built, which refuses and names Anthropic.

The anthropic library reads each as it would a real one: the class of the error follows the
status, the body's type is Anthropic's own, and the request id header is there."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from model_gate import Gate, Provider, anthropic_client
from scrimmage import provider_anthropic, state
from scrimmage.config import Fault
from scrimmage.prices import Rates

FIXTURES = Path(__file__).parent / "fixtures" / "anthropic"
MODEL = "claude-test"


@pytest.fixture(autouse=True)
def gated() -> Any:
    yield
    state.install(None)


def call(word: str, **kw: Any) -> tuple[Gate, Provider, anthropic.Anthropic]:
    run = Gate(Fault("model", word, "always", **kw), hosts=(), prices=((MODEL, Rates(3.0, 15.0)),))
    provider = Provider(run.events, lambda r: httpx2.Response(200, content=b"{}"))
    return run, provider, anthropic_client(provider)


def ask(client: anthropic.Anthropic) -> anthropic.types.Message:
    return client.messages.create(
        model=MODEL, max_tokens=5, messages=[{"role": "user", "content": "hi"}]
    )


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        (400, anthropic.BadRequestError, "invalid_request_error"),
        (401, anthropic.AuthenticationError, "authentication_error"),
        (403, anthropic.PermissionDeniedError, "permission_error"),
        (404, anthropic.NotFoundError, "not_found_error"),
        (409, anthropic.ConflictError, "conflict_error"),
        (413, anthropic.ContentTooLargeError, "request_too_large"),
        (429, anthropic.RateLimitError, "rate_limit_error"),
        (500, anthropic.InternalServerError, "api_error"),
        (529, anthropic.OverloadedError, "overloaded_error"),
    ],
)
def test_a_status_fault_is_the_error_the_library_raises_for_that_status(
    status: int, error: type[Exception], kind: str
) -> None:
    run, provider, client = call(f"status {status}")
    with pytest.raises(error) as caught:
        ask(client)
    assert provider.sent == [], "the faulted request never reached the provider"
    raised: Any = caught.value
    assert raised.status_code == status
    assert raised.body["error"]["type"] == kind
    assert raised.body["type"] == "error"
    assert raised.request_id == "req_scrimmage_injected", "the request-id header is there"
    assert run.line["status"] == status


def test_a_status_fault_carries_its_retry_after() -> None:
    run = Gate(
        Fault("model", "status 529", "always", retry_after=7),
        hosts=(),
        prices=((MODEL, Rates(3.0, 15.0)),),
    )
    provider = Provider(run.events, lambda r: httpx2.Response(200, content=b"{}"))
    client = anthropic_client(provider)
    with pytest.raises(anthropic.OverloadedError) as caught:
        ask(client)
    assert caught.value.response.headers["retry-after"] == "7"


def test_the_injected_401_has_the_shape_of_the_real_one() -> None:
    """Every key and every value but the request id, which is the injected reply's own."""
    real = json.loads((FIXTURES / "real_error_401.json").read_text())
    injected = json.loads(provider_anthropic.error_body(401))
    assert set(injected) == set(real["body"])
    assert injected["type"] == real["body"]["type"]
    assert injected["error"] == real["body"]["error"]
    assert provider_anthropic.error_content_type(401) == real["headers"]["content-type"]
    assert injected["request_id"].startswith("req_")


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (402, "billing_error"),
        (413, "request_too_large"),
        (504, "timeout_error"),
        (418, "invalid_request_error"),
        (503, "api_error"),
    ],
)
def test_the_error_type_follows_the_status_and_any_other_status_falls_back(
    status: int, kind: str
) -> None:
    body = json.loads(provider_anthropic.error_body(status))
    assert body["error"]["type"] == kind
    assert body["error"]["message"]


def test_a_bad_body_is_the_start_of_a_real_reply_and_does_not_parse() -> None:
    run, provider, client = call("bad body")
    with pytest.raises(Exception) as caught:  # the library fails on the JSON it cannot read
        ask(client)
    assert provider.sent == []
    assert run.line["status"] == 200
    cut = provider_anthropic.broken_body("/v1/messages", "chat")
    assert len(cut) == 60
    with pytest.raises(ValueError):
        json.loads(cut)
    real = (FIXTURES / "real_answer.json").read_bytes()
    assert real.startswith(cut), "it is the start of a real reply, byte for byte"
    assert caught.value is not None


def test_a_prompt_over_the_context_window_is_a_400_invalid_request() -> None:
    run, provider, client = call("context too long")
    with pytest.raises(anthropic.BadRequestError) as caught:
        ask(client)
    assert provider.sent == []
    body: Any = caught.value.body
    assert body["error"]["type"] == "invalid_request_error"
    real = json.loads((FIXTURES / "real_context_too_long.json").read_text())
    assert body["error"]["message"] == real["body"]["error"]["message"]
    assert run.line["status"] == 400


def test_bad_tool_args_is_a_mistake_at_the_call_and_says_why_it_can_never_be_built() -> None:
    run, provider, client = call("bad tool args")
    with pytest.raises(anthropic.APIConnectionError) as caught:
        ask(client)
    said = str(caught.value.__cause__)
    assert "input is a JSON object" in said
    assert "not yet" not in said
    assert provider.sent == [], "nothing was sent"
    assert run.line["reason"] == "mistake"


def test_a_streamed_bad_tool_args_gets_the_reason_that_holds_not_turn_streaming_off() -> None:
    """Turning streaming off would not help: the reason that holds for every reply comes first."""
    run, provider, client = call("bad tool args")
    with pytest.raises(anthropic.APIConnectionError) as caught:
        client.messages.create(
            model=MODEL, max_tokens=5, messages=[{"role": "user", "content": "hi"}], stream=True
        )
    said = str(caught.value.__cause__)
    assert "input is a JSON object" in said
    assert "turn streaming off" not in said
    assert provider.sent == [], "nothing was sent"
    assert run.line["reason"] == "mistake"


# The library's default is 2 retries, so 3 attempts in one create(). The gate counts attempts, so
# first N faults the first N attempts of the agent's calls together, retries included.
REAL_ANSWER = (FIXTURES / "real_answer.json").read_bytes()


class Sleeps:
    """The waits the library chose between attempts, kept and never slept, so the test is fast.
    Only the sleep is replaced: the library still works the wait out from the reply's headers
    and its own backoff, and the attempts go through the gate as in a real run."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.waits: list[float] = []
        original = anthropic.Anthropic._calculate_retry_timeout  # pyright: ignore[reportPrivateUsage]

        def sleep(
            self_: Any, *, retries_taken: int, max_retries: int, options: Any, response: Any
        ) -> None:
            remaining = max_retries - retries_taken
            headers = response.headers if response else None
            self.waits.append(original(self_, remaining, options, headers))

        monkeypatch.setattr(anthropic.Anthropic, "_sleep_for_retry", sleep)


def retrying(
    when: str, monkeypatch: pytest.MonkeyPatch, **kw: Any
) -> tuple[Gate, Provider, anthropic.Anthropic, Sleeps]:
    sleeps = Sleeps(monkeypatch)
    run = Gate(
        Fault("model", "status 529", when, **kw), hosts=(), prices=((MODEL, Rates(3.0, 15.0)),)
    )
    provider = Provider(run.events, lambda r: httpx2.Response(200, content=REAL_ANSWER))
    # The library's own default, which the docs' arithmetic is about: 3 attempts a call.
    assert anthropic.DEFAULT_MAX_RETRIES == 2
    client = anthropic_client(provider, max_retries=anthropic.DEFAULT_MAX_RETRIES)
    return run, provider, client, sleeps


def attempts(run: Gate) -> list[int]:
    return [x["status"] for x in run.sink.lines if x.get("kind") == "model"]


def test_first_2_is_got_past_by_the_libraries_own_two_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, provider, client, sleeps = retrying("first 2", monkeypatch)
    assert ask(client).stop_reason == "end_turn"
    assert attempts(run) == [529, 529, 200], "the third attempt is the second retry"
    assert len(provider.sent) == 1
    first, second = sleeps.waits
    assert 0.375 <= first <= 0.5, "0.5 s backoff with up to 25% jitter"
    assert 0.75 <= second <= 1.0, "doubled"


def test_first_3_fails_every_attempt_of_one_call_and_the_agents_next_call_gets_past_on_the_4th(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, provider, client, sleeps = retrying("first 3", monkeypatch)
    with pytest.raises(anthropic.OverloadedError):
        ask(client)
    assert attempts(run) == [529, 529, 529], "1 attempt and 2 retries, all faulted"
    assert provider.sent == []
    assert ask(client).stop_reason == "end_turn", "the agent's own second call"
    assert attempts(run) == [529, 529, 529, 200], "the 4th attempt gets through"
    assert len(provider.sent) == 1
    assert len(sleeps.waits) == 2, "the second call needed no retry"


def test_first_4_still_fails_the_first_call_and_costs_the_second_a_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, _provider, client, sleeps = retrying("first 4", monkeypatch)
    with pytest.raises(anthropic.OverloadedError):
        ask(client)
    assert ask(client).stop_reason == "end_turn"
    assert attempts(run) == [529, 529, 529, 529, 200], "the second call's first attempt is faulted"
    assert len(sleeps.waits) == 3


def test_first_6_fails_both_calls_of_an_agent_that_tries_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, provider, client, _sleeps = retrying("first 6", monkeypatch)
    for _ in range(2):
        with pytest.raises(anthropic.OverloadedError):
            ask(client)
    assert attempts(run) == [529] * 6
    assert provider.sent == []


def test_a_retry_after_on_the_fault_is_the_wait_the_library_takes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run, _provider, client, sleeps = retrying("first 2", monkeypatch, retry_after=3)
    ask(client)
    assert sleeps.waits == [3.0, 3.0], "the header replaces the library's backoff"


def streamed_error(how: str, handler: Any) -> BaseException:
    """A streamed Messages call through the anthropic library, by one of its ways in: what it
    raised."""
    transport = httpx2.MockTransport(handler)
    sync = anthropic.Anthropic(
        base_url="https://api.anthropic.com",
        api_key="k",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=transport),
    )
    args: dict[str, Any] = {
        "model": MODEL,
        "max_tokens": 1,
        "messages": [{"role": "user", "content": "hi"}],
    }

    async def go() -> None:
        async with anthropic.DefaultAsyncHttpxClient(transport=transport) as http:
            client = anthropic.AsyncAnthropic(
                base_url="https://api.anthropic.com", api_key="k", max_retries=0, http_client=http
            )
            async for _ in await client.messages.create(**args, stream=True):
                pass

    try:
        if how == "async":
            asyncio.run(go())
        elif how == "create":
            for _ in sync.messages.create(**args, stream=True):
                pass
        else:
            with sync.messages.stream(**args) as stream:
                for _ in stream:
                    pass
    except Exception as error:
        return error
    raise AssertionError("the call did not raise")


@pytest.mark.parametrize("how", ["create", "stream", "async"])
def test_a_streamed_prompt_over_the_window_is_the_captured_plain_400(how: str) -> None:
    """Captured 28 November 2026: Anthropic answers a streamed request over the window with a
    plain 400, as it does an unstreamed one, and never starts a stream. The library raises
    BadRequestError for the real bytes and for the injected ones alike."""
    real = json.loads((FIXTURES / "real_context_too_long_stream.json").read_text())
    plain = json.loads((FIXTURES / "real_context_too_long.json").read_text())
    assert real["status"] == plain["status"] == 400
    assert real["headers"] == plain["headers"]
    assert set(real["body"]) == set(plain["body"])
    assert real["body"]["error"]["type"] == plain["body"]["error"]["type"]

    def served(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(real["status"], json=real["body"], headers=real["headers"])

    assert type(streamed_error(how, served)) is anthropic.BadRequestError

    run = Gate(
        Fault("model", "context too long", "always"),
        hosts=(),
        prices=((MODEL, Rates(3.0, 15.0)),),
    )
    provider = Provider(run.events, lambda r: httpx2.Response(200, content=b"{}"))
    got = streamed_error(how, provider)
    assert type(got) is anthropic.BadRequestError
    assert provider.sent == [], "the faulted request reached the provider"
    body: Any = got.body
    assert body["error"]["type"] == real["body"]["error"]["type"]
    assert body["error"]["message"] == plain["body"]["error"]["message"]
    assert run.line["status"] == 400


def served_failure(status: int, body: bytes, headers: dict[str, str]) -> Any:
    """What the anthropic library raises for a failure a real server sent, with no gate: a local
    server answers the request with this status, body and headers."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("content-length", 0)))
            self.send_response(status)
            for key, value in {**headers, "content-length": str(len(body))}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = anthropic.Anthropic(
            base_url=f"http://127.0.0.1:{server.server_address[1]}",
            api_key="k",
            max_retries=0,
        )
        with pytest.raises(anthropic.APIStatusError) as caught:
            ask(client)
        return caught.value
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


# What a real server sends for each status, written out from Anthropic's documented error shapes
# ({"type": "error", "error": {"type", "message"}, "request_id"}), not taken from the product's
# own error_body. The 401 is the captured real reply, so its message is the real one; the others
# carry the documented type and a plain message.
REAL_ERRORS = {
    400: ("invalid_request_error", "The request failed with status 400."),
    401: ("authentication_error", "invalid x-api-key"),
    403: ("permission_error", "The request failed with status 403."),
    404: ("not_found_error", "The requested resource could not be found."),
    413: ("request_too_large", "The request failed with status 413."),
    429: ("rate_limit_error", "The request failed with status 429."),
    500: ("api_error", "The request failed with status 500."),
    529: ("overloaded_error", "Overloaded"),
}


def real_body(status: int, request_id: str) -> dict[str, Any]:
    kind, message = REAL_ERRORS[status]
    return {
        "type": "error",
        "error": {"type": kind, "message": message},
        "request_id": request_id,
    }


@pytest.mark.parametrize("status", sorted(REAL_ERRORS))
def test_an_injected_status_reads_as_a_real_server_failure_on_the_installed_library(
    status: int,
) -> None:
    """The injected reply and one a real server sends, through the same library with no gate:
    the same class, status and body, and the same text when printed. The real side's body is
    written out above, apart from the product, so a wrong injected body fails here. The text is
    the library's own and changes between releases, so it is compared and never written down."""
    # The real server is asked first: a gate, once built, answers every call in the process.
    real_id = "req_011RealServerReplyId"
    sent = json.dumps(real_body(status, real_id), separators=(",", ":")).encode()
    real = served_failure(status, sent, {"content-type": "application/json", "request-id": real_id})
    run, _provider, client = call(f"status {status}")
    with pytest.raises(anthropic.APIStatusError) as caught:
        ask(client)
    injected: Any = caught.value
    assert run.line["status"] == status
    assert type(injected) is type(real)
    assert injected.status_code == real.status_code
    assert injected.request_id == provider_anthropic.REQUEST_ID
    assert real.request_id == real_id
    assert injected.body == real_body(status, provider_anthropic.REQUEST_ID)
    assert str(injected) == str(real).replace(real_id, provider_anthropic.REQUEST_ID)


def test_the_injected_401_prints_as_the_captured_real_one_does_on_the_installed_library() -> None:
    captured = json.loads((FIXTURES / "real_error_401.json").read_text())
    body = json.dumps(captured["body"], separators=(",", ":")).encode()
    real = served_failure(401, body, captured["headers"])
    _run, _provider, client = call("status 401")
    with pytest.raises(anthropic.AuthenticationError) as caught:
        ask(client)
    shown = str(real).replace(captured["body"]["request_id"], provider_anthropic.REQUEST_ID)
    assert str(caught.value) == shown
