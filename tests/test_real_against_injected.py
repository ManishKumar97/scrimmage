"""An agent cannot tell an injected failure from the real one, because its code sees the same."""

import copy
import gzip
import json
import shutil
import socket
import struct
import threading
import time
import types
from collections.abc import Callable
from typing import Any

import anyio
import openai
import pytest
from pydantic import SecretStr

from conftest import ACME, EXAMPLE_FAULT, Project
from fakes.openai_server import FakeOpenAI
from scrimmage import http_gate
from scrimmage import provider_openai as openai_table
from test_connection_faults import PATH_IDS, PATHS, WEB, gated, install
from test_reply_faults import (
    FIXTURES,
    JSON_HEADERS,
    MODEL,
    QUESTION,
    REAL_ANSWER,
    REAL_RESPONSE,
    REAL_TOOL_CALL,
    SPECS,
    THAI,
    Loopback,
    as_real,
    but_tools,
    completion,
    each_library,
    fields_of,
    gate_on,
    loopback,
    model_lines,
    responses_api,
    send,
    sync_and_async,
    web_lines,
)

__all__ = ["gated", "loopback"]  # the fixtures, used by name

pytestmark = [
    pytest.mark.slow,
    # langsmith, which langchain_openai loads, calls a function that Python 3.14 deprecates.
    pytest.mark.filterwarnings(
        "ignore:'asyncio.iscoroutinefunction' is deprecated:DeprecationWarning"
    ),
]


def read_capture(name: str) -> dict[str, Any]:
    """A reply saved from OpenAI, as its status, headers and body."""
    return json.loads((FIXTURES / name).read_text())


def ask_openai(server: Loopback, **request: Any) -> Any:
    """One chat call through the openai library, with its default retries."""
    api = openai.OpenAI(base_url=server.url, api_key="test")
    kw: dict[str, Any] = {"model": MODEL, "messages": QUESTION, **request}
    return api.chat.completions.create(**kw)


def ask_langchain(server: Loopback, tools: Any = (), use_responses_api: bool = False) -> Any:
    from langchain_openai import ChatOpenAI

    model = ChatOpenAI(
        model=MODEL,
        base_url=server.url,
        api_key=SecretStr("test"),
        max_retries=0,
        use_responses_api=use_responses_api,
    )
    agent = model.bind_tools(tools) if tools else model
    return agent.invoke("Where is order 1234?")


# A tool that times out


def tool_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in lines if line.get("call") == "tool:get_order"]


def tool_errors_sent(model: FakeOpenAI) -> set[str]:
    """What the agent told the model about failed tools, without the error's own message."""
    return {
        ":".join(message["content"].split(":")[:2])
        for request in model.requests
        for message in request["messages"]
        if message["role"] == "tool" and message["content"].startswith("error")
    }


def test_an_agent_handles_a_real_tool_timeout_and_an_injected_one_the_same_way(
    project: Project,
    fake_openai: Callable[[list[str]], FakeOpenAI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project.edit("[agent]\n", "[agent]\nruns = 1\n")
    injected_model = fake_openai(ACME)
    records = project.test(injected_model).records()
    fault_run = next(lines for lines in records if lines[-1]["row"] == "fault 1")
    [injected] = tool_lines(fault_run)

    # Now let get_order really run, against an orders system that never answers.
    shutil.rmtree(project.root / "scrimmage-runs")
    project.edit('"tool:check_inventory"', '"tool:check_inventory", "tool:get_order"')
    project.edit('[[test.mock]]\ncall    = "tool:get_order"\nreturns = "shipped, Oct 30"\n', "")
    project.edit(EXAMPLE_FAULT, "")
    real_model = fake_openai(ACME)
    with socket.create_server(("127.0.0.1", 0)) as silent_system:
        monkeypatch.setenv("ACME_ORDERS", f"127.0.0.1:{silent_system.getsockname()[1]}")
        [real_run] = project.test(real_model).records()
    [real] = tool_lines(real_run)

    assert (injected["action"], real["action"]) == ("fault", "real")
    assert injected["error"].split(":")[0] == real["error"].split(":")[0] == "TimeoutError"
    assert tool_errors_sent(injected_model) == tool_errors_sent(real_model)
    assert tool_errors_sent(real_model) == {"error: TimeoutError"}


# Connections that fail


def url_that_refuses() -> str:
    """A port that nothing listens on any more."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        return f"http://127.0.0.1:{server.getsockname()[1]}"


def url_that_resets() -> str:
    """A server that reads one request and resets the connection."""
    server = socket.create_server(("127.0.0.1", 0))

    def reset_one_connection() -> None:
        with server:
            connection, _ = server.accept()
            connection.recv(65536)
            # With a linger time of zero, close sends a reset.
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            connection.close()

    threading.Thread(target=reset_one_connection, daemon=True).start()
    return f"http://127.0.0.1:{server.getsockname()[1]}"


def error_chain(error: BaseException) -> list[tuple[object, ...]]:
    """What code can see of an error and of each error under it."""
    links: list[tuple[object, ...]] = []
    link: BaseException | None = error
    while link is not None:
        cause, context = link.__cause__, link.__context__
        if isinstance(link, anyio.BrokenResourceError):
            context = None  # anyio's own IndexError, which Scrimmage does not copy
        errno = getattr(link, "errno", None)
        links.append((type(link), errno, type(cause), type(context), link.__suppress_context__))
        link = cause or context
    return links


@pytest.mark.parametrize(
    ("fault", "failing_url"),
    [("refused", url_that_refuses), ("reset", url_that_resets)],
    ids=["refused", "reset"],
)
@pytest.mark.parametrize(("library", "sync"), PATHS, ids=PATH_IDS)
def test_a_failed_connection_raises_the_same_error_real_or_injected(
    gated: None, fault: str, failing_url: Callable[[], str], library: str, sync: bool
) -> None:
    with pytest.raises(Exception) as real:
        send(library, sync, "GET", failing_url())
    sink, _ = install(fault)
    with pytest.raises(Exception) as injected:
        send(library, sync, "GET", WEB)
    assert [line["action"] for line in web_lines(sink)] == ["fault"]
    assert error_chain(injected.value) == error_chain(real.value)
    assert str(injected.value) == str(real.value)


@pytest.mark.parametrize(("library", "sync"), PATHS, ids=PATH_IDS)
def test_an_unknown_host_raises_the_same_error_real_or_injected(
    gated: None, library: str, sync: bool
) -> None:
    with pytest.raises(Exception) as real:
        send(library, sync, "GET", "http://no-such-host.invalid")
    if any(socket.EAI_AGAIN in link for link in error_chain(real.value)):
        pytest.skip("this machine has no DNS resolver")
    sink, _ = install("dns")
    with pytest.raises(Exception) as injected:
        send(library, sync, "GET", WEB)
    assert [line["action"] for line in web_lines(sink)] == ["fault"]
    assert error_chain(injected.value) == error_chain(real.value)
    # The words after the error number differ between operating systems.
    assert str(injected.value).split("]")[0] == str(real.value).split("]")[0]


# Replies that are broken or refused


@pytest.mark.parametrize(
    ("fault", "headers", "body"),
    [
        ("empty", {}, b""),
        (
            "bad body",
            {"content-type": "application/json; charset=utf-8"},
            http_gate.BROKEN_WEB_BODY,
        ),
    ],
    ids=["empty", "bad body"],
)
@each_library
def test_a_broken_web_reply_looks_the_same_real_or_injected(
    gated: None,
    loopback: Loopback,
    fault: str,
    headers: dict[str, str],
    body: bytes,
    library: str,
    sync: bool,
) -> None:
    loopback.headers, loopback.body = headers, body
    real = send(library, sync, "POST", loopback.url)
    install(fault)
    injected = send(library, sync, "POST", WEB)
    assert (injected.status_code, injected.content) == (real.status_code, real.content)
    for name in ("content-type", "content-length"):
        assert injected.headers.get(name) == real.headers.get(name)
    for reply in (real, injected):
        with pytest.raises(json.JSONDecodeError):
            reply.json()


def test_a_broken_model_reply_raises_the_same_error_real_or_injected(
    gated: None, loopback: Loopback
) -> None:
    sink, _ = gate_on("bad body")
    with pytest.raises(json.JSONDecodeError) as injected:
        ask_openai(loopback)
    assert loopback.seen == []
    as_real(loopback, openai_table.BROKEN_BODY)
    with pytest.raises(json.JSONDecodeError) as real:
        ask_openai(loopback)
    assert injected.value.pos == real.value.pos
    # Neither is retried.
    assert len(model_lines(sink)) == len(loopback.seen) == 1


def test_a_rate_limit_makes_the_openai_library_wait_the_same_real_or_injected(
    gated: None, loopback: Loopback, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    # The library keeps each wait here and does not sleep.
    clock = types.SimpleNamespace(sleep=waits.append, time=time.time)
    monkeypatch.setattr("openai._base_client.time", clock)

    sink, _ = gate_on("status 429", retry_after=30)
    with pytest.raises(openai.RateLimitError) as injected:
        ask_openai(loopback)
    assert loopback.seen == []
    injected_waits = waits.copy()
    waits.clear()

    loopback.headers = {**JSON_HEADERS, "retry-after": "30"}
    as_real(loopback, openai_table.error_body(429), 429)
    with pytest.raises(openai.RateLimitError) as real:
        ask_openai(loopback)
    assert injected_waits == waits == [30, 30]
    assert len(model_lines(sink)) == len(loopback.seen) == 3
    assert injected.value.body == real.value.body
    assert injected.value.response.headers["retry-after"] == "30"


# Real model replies that a fault changes


def test_a_chat_reply_cut_by_the_token_limit_reads_the_same_real_or_injected(
    gated: None, loopback: Loopback
) -> None:
    def parse() -> Any:
        api = openai.OpenAI(base_url=loopback.url, api_key="test")
        return api.chat.completions.parse(model=MODEL, messages=QUESTION)  # type: ignore[arg-type]

    gate_on("truncate")
    injected, _ = completion(loopback)
    injected_message = ask_langchain(loopback)
    with pytest.raises(openai.LengthFinishReasonError) as injected_error:
        parse()

    capture = read_capture("real_chat_truncated.json")
    as_real(loopback, json.dumps(capture["body"]).encode())
    real, _ = completion(loopback)
    real_message = ask_langchain(loopback)
    with pytest.raises(openai.LengthFinishReasonError) as real_error:
        parse()

    assert fields_of(injected) == fields_of(real)
    assert injected.choices[0].finish_reason == real.choices[0].finish_reason == "length"
    assert fields_of(injected_error.value.completion) == fields_of(real_error.value.completion)
    assert type(injected_message) is type(real_message)
    assert injected_message.response_metadata["finish_reason"] == "length"
    assert real_message.response_metadata["finish_reason"] == "length"


def test_a_chat_tool_call_cut_by_the_token_limit_is_the_same_400_real_or_injected(
    gated: None, loopback: Loopback
) -> None:
    gate_on("truncate")
    loopback.body = REAL_TOOL_CALL
    with pytest.raises(openai.BadRequestError) as injected:
        ask_openai(loopback, tools=SPECS)
    with pytest.raises(openai.BadRequestError) as injected_langchain:
        ask_langchain(loopback, SPECS)
    assert len(loopback.seen) == 2  # each real call was sent once, with no retry

    capture = read_capture("real_chat_tool_call_truncated_auto.json")
    as_real(loopback, json.dumps(capture["body"]).encode(), capture["status"])
    with pytest.raises(openai.BadRequestError) as real:
        ask_openai(loopback, tools=SPECS)
    with pytest.raises(openai.BadRequestError) as real_langchain:
        ask_langchain(loopback, SPECS)
    assert len(loopback.seen) == 2

    assert injected.value.body == real.value.body
    assert str(injected.value) == str(real.value)
    content_type = real.value.response.headers["content-type"]
    assert injected.value.response.headers["content-type"] == content_type
    assert type(injected_langchain.value) is type(real_langchain.value)
    assert str(injected_langchain.value) == str(real_langchain.value)


def test_broken_tool_arguments_read_the_same_real_or_injected(
    gated: None, loopback: Loopback
) -> None:
    gate_on("bad tool args")
    loopback.body = REAL_TOOL_CALL
    injected, _ = completion(loopback, tools=SPECS)
    injected_message = ask_langchain(loopback, SPECS)

    # The real side is a real tool call that loses its closing brace here.
    broken = json.loads(REAL_TOOL_CALL)
    [call] = broken["choices"][0]["message"]["tool_calls"]
    assert call["function"]["arguments"] == '{"order_id":"1234"}'
    call["function"]["arguments"] = '{"order_id":"1234"'
    as_real(loopback, json.dumps(broken).encode())
    real, _ = completion(loopback, tools=SPECS)
    real_message = ask_langchain(loopback, SPECS)

    assert injected.model_dump() == real.model_dump()
    assert injected_message.tool_calls == real_message.tool_calls == []
    assert injected_message.invalid_tool_calls == real_message.invalid_tool_calls
    [invalid] = real_message.invalid_tool_calls
    assert (invalid["name"], invalid["args"]) == ("get_order", '{"order_id":"1234"')


@sync_and_async
def test_a_garbled_chat_reply_reads_like_a_real_one(
    gated: None, loopback: Loopback, sync: bool
) -> None:
    loopback.headers = {**JSON_HEADERS, "content-encoding": "gzip"}
    loopback.body = gzip.compress(REAL_ANSWER)
    gate_on("garble")
    injected, injected_bytes = completion(loopback, sync)
    injected_message = ask_langchain(loopback)
    assert THAI in injected.choices[0].message.content
    assert injected_message.content == injected.choices[0].message.content

    as_real(loopback, loopback.body)
    real, _ = completion(loopback, sync)
    assert fields_of(injected) == fields_of(real)

    # A real server that sends the garbled bytes gives the agent the same reply.
    loopback.headers = JSON_HEADERS
    loopback.body = injected_bytes
    resent, _ = completion(loopback, sync)
    assert resent.model_dump() == injected.model_dump()


def test_a_responses_reply_cut_by_the_token_limit_reads_the_same_real_or_injected(
    gated: None, loopback: Loopback
) -> None:
    gate_on("truncate")
    loopback.body = json.dumps(REAL_RESPONSE).encode()
    injected = responses_api(loopback)
    assert loopback.seen == ["/v1/responses"]
    as_real(loopback, json.dumps(read_capture("real_response_incomplete.json")["body"]).encode())
    real = responses_api(loopback)

    # Only the request for the whole answer offered a tool.
    assert but_tools(fields_of(injected)) == but_tools(fields_of(real))
    assert injected.status == real.status == "incomplete"
    assert injected.incomplete_details == real.incomplete_details
    assert injected.completed_at is None and real.completed_at is None
    assert [item.status for item in injected.output] == [item.status for item in real.output]
    assert injected.output_text == "Order 1234 has"
    # The team still pays for the whole answer.
    assert injected.usage.output_tokens == REAL_RESPONSE["usage"]["output_tokens"]


def test_a_responses_tool_call_cut_by_the_token_limit_reads_the_same_real_or_injected(
    gated: None, loopback: Loopback
) -> None:
    cut = read_capture("real_response_function_call_truncated.json")["body"]
    # The same reply as it would be without the limit.
    whole = copy.deepcopy(cut)
    whole.update(status="completed", incomplete_details=None, completed_at=whole["created_at"])
    [whole_call] = whole["output"]
    whole_call.update(status="completed", arguments=whole_call["arguments"] + '1234"}')

    gate_on("truncate")
    loopback.body = json.dumps(whole).encode()
    injected = responses_api(loopback, tools=whole["tools"])
    assert loopback.seen == ["/v1/responses"]
    as_real(loopback, json.dumps(cut).encode())
    real = responses_api(loopback, tools=whole["tools"])

    assert fields_of(injected) == fields_of(real)
    assert injected.status == real.status == "incomplete"
    assert injected.incomplete_details == real.incomplete_details
    [injected_call], [real_call] = injected.output, real.output
    assert injected_call.status == real_call.status == "incomplete"
    assert injected_call.call_id == real_call.call_id
    assert injected_call.id != real_call.id
    assert whole_call["arguments"].startswith(injected_call.arguments)
    for call in (injected_call, real_call):
        with pytest.raises(json.JSONDecodeError):
            json.loads(call.arguments)


def test_a_garbled_responses_reply_reads_like_a_real_one(gated: None, loopback: Loopback) -> None:
    gate_on("garble")
    loopback.body = json.dumps(REAL_RESPONSE).encode()
    injected = responses_api(loopback)
    injected_message = ask_langchain(loopback, use_responses_api=True)
    assert loopback.seen == ["/v1/responses"] * 2
    as_real(loopback, loopback.body)
    real = responses_api(loopback)
    real_message = ask_langchain(loopback, use_responses_api=True)

    assert fields_of(injected) == fields_of(real)
    assert injected.output_text == f"Order 1234 has been {THAI}" != real.output_text
    assert type(injected_message) is type(real_message)
    assert injected_message.text == injected.output_text
    assert injected_message.id != real_message.id
    assert sorted(injected_message.response_metadata) == sorted(real_message.response_metadata)
