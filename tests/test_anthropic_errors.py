"""The errors an agent gets from the real anthropic library when a fault breaks its model call."""

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from model_gate import Gate, Provider, anthropic_client
from scrimmage import state
from scrimmage.config import Fault
from scrimmage.prices import Rates
from scrimmage.provider_anthropic import REQUEST_ID

FIXTURES = Path(__file__).parent / "fixtures" / "anthropic"
REAL_ANSWER = (FIXTURES / "real_answer.json").read_bytes()
REQUEST: dict[str, Any] = {
    "model": "claude-test",
    "max_tokens": 5,
    "messages": [{"role": "user", "content": "hi"}],
}
PRICES = (("claude-test", Rates(3.0, 15.0)),)


@pytest.fixture(autouse=True)
def end_the_run() -> Iterator[None]:
    yield
    state.install(None)


def start_run(
    do: str, when: str = "always", retry_after: int | None = None
) -> tuple[Gate, Provider]:
    """Start a run with this fault, in front of a provider that would give a good answer."""
    run = Gate(Fault("model", do, when, retry_after=retry_after), hosts=(), prices=PRICES)
    return run, Provider(run.events, lambda _: httpx2.Response(200, content=REAL_ANSWER))


def ask(provider: Provider) -> None:
    anthropic_client(provider).messages.create(**REQUEST)


def ask_streamed(provider: Provider) -> None:
    for _ in anthropic_client(provider).messages.create(**REQUEST, stream=True):
        pass


def ask_streamed_async(provider: Provider) -> None:
    async def read_stream() -> None:
        http = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(provider))
        async with anthropic.AsyncAnthropic(
            base_url="https://api.anthropic.com", api_key="k", max_retries=0, http_client=http
        ) as client:
            async for _ in await client.messages.create(**REQUEST, stream=True):
                pass

    asyncio.run(read_stream())


def statuses(run: Gate) -> list[int]:
    return [line["status"] for line in run.sink.lines if line["kind"] == "model"]


# Messages from real replies and Anthropic's docs. Any other status gets a plain message.
KNOWN_MESSAGES = {
    401: "invalid x-api-key",
    404: "The requested resource could not be found.",
    529: "Overloaded",
}


@pytest.mark.parametrize(
    ("status", "error_type", "name"),
    [
        (400, anthropic.BadRequestError, "invalid_request_error"),
        (401, anthropic.AuthenticationError, "authentication_error"),
        (402, anthropic.APIStatusError, "billing_error"),
        (403, anthropic.PermissionDeniedError, "permission_error"),
        (404, anthropic.NotFoundError, "not_found_error"),
        (409, anthropic.ConflictError, "conflict_error"),
        (413, anthropic.ContentTooLargeError, "request_too_large"),
        (418, anthropic.APIStatusError, "invalid_request_error"),  # not in Anthropic's docs
        (429, anthropic.RateLimitError, "rate_limit_error"),
        (500, anthropic.InternalServerError, "api_error"),
        (503, anthropic.InternalServerError, "api_error"),  # not in Anthropic's docs
        (504, anthropic.InternalServerError, "timeout_error"),
        (529, anthropic.OverloadedError, "overloaded_error"),
    ],
)
def test_a_status_fault_raises_the_librarys_error_for_that_status(
    status: int, error_type: type[anthropic.APIStatusError], name: str
) -> None:
    run, provider = start_run(f"status {status}")
    with pytest.raises(error_type) as caught:
        ask(provider)
    error = caught.value
    message = KNOWN_MESSAGES.get(status, f"The request failed with status {status}.")
    assert error.status_code == status
    assert error.body == {
        "type": "error",
        "error": {"type": name, "message": message},
        "request_id": REQUEST_ID,
    }
    assert error.request_id == REQUEST_ID
    assert "retry-after" not in error.response.headers
    assert provider.sent == []
    assert run.budget.reserved == []
    assert statuses(run) == [status]


@pytest.mark.parametrize(
    ("fault", "saved_reply", "send"),
    [
        ("status 401", "real_error_401", ask),
        ("context too long", "real_context_too_long", ask),
        ("context too long", "real_context_too_long_stream", ask_streamed),
        ("context too long", "real_context_too_long_stream", ask_streamed_async),
    ],
    ids=["401", "too long", "too long streamed", "too long streamed async"],
)
def test_a_fault_gives_the_same_error_as_a_saved_real_reply(
    fault: str, saved_reply: str, send: Callable[[Provider], None]
) -> None:
    saved = json.loads((FIXTURES / f"{saved_reply}.json").read_text())
    # Only the request id differs, and the length of the prompt in the streamed reply.
    saved["body"]["request_id"] = REQUEST_ID
    message = saved["body"]["error"]["message"]
    saved["body"]["error"]["message"] = message.replace("210030 tokens", "210023 tokens")
    headers = {**saved["headers"], "request-id": REQUEST_ID}
    real_reply = httpx2.Response(saved["status"], json=saved["body"], headers=headers)
    with pytest.raises(anthropic.APIStatusError) as caught:
        send(Provider([], lambda _: real_reply))
    real = caught.value

    run, provider = start_run(fault)
    with pytest.raises(anthropic.APIStatusError) as caught:
        send(provider)
    injected = caught.value

    assert type(injected) is type(real)
    assert str(injected) == str(real)
    assert injected.body == real.body
    assert injected.response.headers["content-type"] == real.response.headers["content-type"]
    assert provider.sent == []
    assert run.budget.reserved == []
    assert statuses(run) == [saved["status"]]


def test_bad_body_is_the_start_of_a_real_reply_that_the_library_cannot_read() -> None:
    run, provider = start_run("bad body")
    with pytest.raises(json.JSONDecodeError):
        ask(provider)
    body = run.result()
    assert len(body) == 60
    assert REAL_ANSWER.decode().startswith(body)
    assert provider.sent == []
    assert statuses(run) == [200]


@pytest.mark.parametrize("send", [ask, ask_streamed])
def test_bad_tool_args_is_a_test_mistake_that_says_why(send: Callable[[Provider], None]) -> None:
    run, provider = start_run("bad tool args")
    with pytest.raises(anthropic.APIConnectionError) as caught:
        send(provider)
    reason = str(caught.value.__cause__)
    assert "input is a JSON object" in reason
    # That advice would not help, because a reply that is not streamed cannot have this fault.
    assert "turn streaming off" not in reason
    assert provider.sent == []
    assert run.line["reason"] == "mistake"


# The library makes 3 attempts for each call, and a fault counts attempts


def test_first_3_outlasts_the_librarys_retries_and_the_next_call_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _: None)
    run, provider = start_run("status 529", "first 3")
    client = anthropic_client(provider, max_retries=anthropic.DEFAULT_MAX_RETRIES)
    with pytest.raises(anthropic.OverloadedError):
        client.messages.create(**REQUEST)
    assert statuses(run) == [529, 529, 529]
    assert provider.sent == []

    assert client.messages.create(**REQUEST).stop_reason == "end_turn"
    assert statuses(run) == [529, 529, 529, 200]
    assert len(provider.sent) == 1


def test_the_library_waits_for_retry_after_and_gets_past_first_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []
    monkeypatch.setattr(time, "sleep", waits.append)
    run, provider = start_run("status 429", "first 2", retry_after=3)
    client = anthropic_client(provider, max_retries=anthropic.DEFAULT_MAX_RETRIES)
    assert client.messages.create(**REQUEST).stop_reason == "end_turn"
    assert statuses(run) == [429, 429, 200]
    assert waits == [3.0, 3.0]
    assert len(provider.sent) == 1
