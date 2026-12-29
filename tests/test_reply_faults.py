"""Faults that break or replace a reply, on web requests and on model calls."""

import asyncio
import dataclasses
import gzip
import http.server
import json
import re
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import openai
import pydantic
import pytest
from pydantic import SecretStr

from conftest import EXAMPLE_FAULT, Project
from fakes.openai_server import FakeOpenAI
from scrimmage import changes, cli, config, http_gate, runner, show, state, suggest
from scrimmage import provider_openai as openai_table
from scrimmage.config import Fault, ModelHost
from scrimmage.decide import MISTAKE_REFUSAL
from scrimmage.errors import ScrimmageMockError
from scrimmage.plan import Plan
from scrimmage.redact import REMOVED
from test_connection_faults import LIBRARIES, WEB, Counting, gated, install, never_stopped
from test_http_gate import Sink
from test_model_faults import sent_only_the_real_calls

__all__ = ["gated"]  # the fixture, used by name

FIXTURES = Path(__file__).parent / "fixtures" / "openai"
MODEL = "gpt-4o-mini"
QUESTION = [{"role": "user", "content": "Where is order 1234?"}]
TOOL_NAMES = ("get_order", "get_stock")
# The same two tools, as each OpenAI API writes them.
SPECS = [
    {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
    for name in TOOL_NAMES
]
RESPONSE_SPECS = [
    {"type": "function", "name": name, "parameters": {"type": "object"}} for name in TOOL_NAMES
]
# A tool offered in the older functions field.
OLD_FUNCTIONS = [{"name": "legacy_lookup", "parameters": {"type": "object"}}]

REAL_ANSWER = (FIXTURES / "real_chat_answer.json").read_bytes()
REAL_ANSWER_BR = (FIXTURES / "real_chat_answer_br.bin").read_bytes()
REAL_TOOL_CALL = (FIXTURES / "real_chat_tool_call.json").read_bytes()
REAL_RESPONSE = json.loads((FIXTURES / "real_response_answer.json").read_text())["body"]
JSON_HEADERS = {"content-type": "application/json", "x-request-id": "req_real"}
THAI = "สวัสดี"  # the text garble puts in a reply

SYNC_IDS = ["sync", "async"]
sync_and_async = pytest.mark.parametrize("sync", [True, False], ids=SYNC_IDS)
each_library = pytest.mark.parametrize(
    ("library", "sync"), [("httpx", True), ("httpx2", False)], ids=["httpx sync", "httpx2 async"]
)


class Order(pydantic.BaseModel):
    status: str


class Loopback:
    """A model server on this machine that sends one reply and keeps the path of each request."""

    def __init__(self) -> None:
        self.body = REAL_ANSWER
        self.status = 200
        self.headers = dict(JSON_HEADERS)
        self.seen: list[str] = []
        loop = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                loop.seen.append(self.path)
                self.send_response(loop.status)
                for name, value in loop.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(loop.body)))
                self.end_headers()
                self.wfile.write(loop.body)

            def log_message(self, format: str, *args: object) -> None:
                del format, args

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def loopback() -> Iterator[Loopback]:
    server = Loopback()
    server.thread.start()
    yield server
    server.server.shutdown()
    server.server.server_close()
    server.thread.join()


def fault_plan(word: str, when: str = "always", **fault: Any) -> Plan:
    """A run with this fault on its model calls."""
    tools = ("acme.tools:get_order", "acme.tools:get_stock", "acme.tools:legacy_lookup")
    return Plan(
        "run-1", "t", "row", (), (Fault("model", word, when, model=MODEL, **fault),), tools, (),
        60.0, model_hosts=(ModelHost("127.0.0.1", "openai"),), budget_usd=1.0,
    )  # fmt: skip


def gate_plan(plan: Plan) -> tuple[Sink, Counting]:
    """Start this run. Return its record and its budget."""
    sink, budget = Sink(), Counting()
    run = state.RunState(plan, sink, [])
    state.install(run)
    ctx = http_gate.Context(run, budget, sink, never_stopped)
    for name, module in LIBRARIES.items():
        http_gate.patch(module, ctx, name)
    return sink, budget


def gate_on(word: str, when: str = "always", **fault: Any) -> tuple[Sink, Counting]:
    return gate_plan(fault_plan(word, when, **fault))


def send(
    library: str, sync: bool, method: str, url: str, body: object = None, network: Any = None
) -> Any:
    """Send one request through httpx or httpx2. network answers in place of the real one."""
    module: Any = LIBRARIES[library]
    transport = module.MockTransport(network) if network else None
    if sync:
        with module.Client(transport=transport) as client:
            return client.request(method, url, json=body)

    async def go() -> Any:
        async with module.AsyncClient(transport=transport) as client:
            return await client.request(method, url, json=body)

    return asyncio.run(go())


def ask(server: Loopback, sync: bool = True, **request: Any) -> Any:
    """Send one chat request and return the reply just as the agent's HTTP client gets it."""
    body = {"model": MODEL, "messages": QUESTION, **request}
    return send("httpx2", sync, "POST", f"{server.url}/chat/completions", body)


def completion(server: Loopback, sync: bool = True, **request: Any) -> tuple[Any, bytes]:
    """One chat call through the openai library. Return the parsed reply and its bytes."""
    kw: dict[str, Any] = {"model": MODEL, "messages": QUESTION, **request}
    if sync:
        api = openai.OpenAI(base_url=server.url, api_key="test", max_retries=0)
        raw = api.chat.completions.with_raw_response.create(**kw)
        return raw.parse(), raw.http_response.content

    async def go() -> tuple[Any, bytes]:
        api = openai.AsyncOpenAI(base_url=server.url, api_key="test", max_retries=0)
        raw = await api.chat.completions.with_raw_response.create(**kw)
        return raw.parse(), raw.http_response.content

    return asyncio.run(go())


def responses_api(server: Loopback, sync: bool = True, how: str = "create", **request: Any) -> Any:
    """One Responses call through the openai library. how is create or parse."""
    kw: dict[str, Any] = {"model": MODEL, "input": "Where is order 1234?", **request}
    if sync:
        api = openai.OpenAI(base_url=server.url, api_key="test", max_retries=0)
        return getattr(api.responses, how)(**kw)

    async def go() -> Any:
        api = openai.AsyncOpenAI(base_url=server.url, api_key="test", max_retries=0)
        return await getattr(api.responses, how)(**kw)

    return asyncio.run(go())


def called_tool(server: Loopback, **request: Any) -> str:
    """The name of the tool the model calls in its reply to one chat request."""
    reply, _ = completion(server, **request)
    return reply.choices[0].message.tool_calls[0].function.name


def fields_of(value: object) -> object:
    """The names of the fields a reply sets, at every depth, and of those the library lacks."""
    if isinstance(value, pydantic.BaseModel):
        known = {name: fields_of(getattr(value, name)) for name in value.model_fields_set}
        return {**known, "unknown": sorted(value.model_extra or {})}
    if isinstance(value, list):
        return [fields_of(item) for item in cast("list[object]", value)]
    return None


def but_tools(fields: object) -> dict[str, object]:
    """The fields without tools, which only repeats the request's own."""
    return {**cast("dict[str, object]", fields), "tools": None}


def as_real(server: Loopback, body: bytes, status: int = 200) -> None:
    """End the run, and have the server send this reply as a real model would."""
    state.install(None)
    server.body, server.status = body, status
    server.seen.clear()


def model_lines(sink: Sink) -> list[dict[str, Any]]:
    return [line for line in sink.lines if line.get("kind") == "model"]


def web_lines(sink: Sink) -> list[dict[str, Any]]:
    return [line for line in sink.lines if line.get("kind") == "http"]


# empty and bad body


@each_library
@pytest.mark.parametrize(
    ("word", "content_type", "content"),
    [
        ("empty", None, b""),
        ("bad body", "application/json; charset=utf-8", b'{"data": [{"id": 1, "name": "'),
    ],
    ids=["empty", "bad body"],
)
def test_a_broken_web_reply_is_a_200_and_the_request_is_not_sent(
    gated: None, word: str, content_type: str | None, content: bytes, library: str, sync: bool
) -> None:
    sink, _ = install(word)
    reached: list[object] = []
    response = send(library, sync, "GET", WEB, network=reached.append)
    assert reached == []
    assert response.status_code == 200 and response.content == content
    assert response.headers.get("content-type") == content_type
    assert response.headers["content-length"] == str(len(content))
    [line] = web_lines(sink)
    assert line["action"] == "fault" and line["status"] == 200


def test_a_head_request_under_bad_body_gets_no_body(gated: None) -> None:
    sink, _ = install("bad body")
    reached: list[object] = []
    response = send("httpx2", True, "HEAD", WEB, network=reached.append)
    assert reached == []
    assert response.status_code == 200 and response.content == b""
    assert response.headers["content-length"] == str(len(http_gate.BROKEN_WEB_BODY))
    [line] = web_lines(sink)
    assert line["action"] == "fault" and line["status"] == 200


@pytest.mark.parametrize(
    ("call", "path", "request_body", "start"),
    [
        ("model", "chat/completions", {"messages": QUESTION, "stream": False},
         openai_table.BROKEN_BODY),
        ("model:*/embeddings", "embeddings", {"input": "hi"},
         (FIXTURES / "embedding.json").read_bytes()[:60]),
        ("model", "responses", {"input": "hi"},
         (FIXTURES / "response_text.json").read_bytes()[:60]),
    ],
    ids=["chat", "embeddings", "responses"],
)  # fmt: skip
def test_bad_body_on_a_model_call_is_the_start_of_a_real_reply(
    gated: None, call: str, path: str, request_body: dict[str, object], start: bytes
) -> None:
    sink, _ = install("bad body", call)
    reached: list[object] = []
    url = f"https://api.openai.com/v1/{path}"
    response = send(
        "httpx2", True, "POST", url, {"model": MODEL, **request_body}, network=reached.append
    )
    assert reached == []
    assert response.status_code == 200 and response.content == start
    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-request-id"] == "req_scrimmage_injected"
    with pytest.raises(json.JSONDecodeError):
        response.json()
    [line] = model_lines(sink)
    assert line["action"] == "fault"


def test_the_openai_library_raises_on_a_bad_body_and_does_not_retry(
    gated: None, loopback: Loopback
) -> None:
    sink, budget = gate_on("bad body")
    api = openai.OpenAI(base_url=loopback.url, api_key="test", max_retries=2)
    with pytest.raises(json.JSONDecodeError):
        api.chat.completions.create(model=MODEL, messages=QUESTION)  # type: ignore[arg-type]
    assert loopback.seen == []
    [line] = model_lines(sink)
    assert line["action"] == "fault" and line["status"] == 200
    assert budget.asked == 0 and sink.settles == [] and "cost_usd" not in line


@pytest.mark.parametrize(
    ("call", "word"), [("http:a.acme", "empty"), ("http:a.acme", "bad body"), ("model", "bad body")]
)
def test_a_fault_on_a_kind_of_call_it_can_break_loads(call: str, word: str) -> None:
    table = {"call": call, "do": word, "when": "first 1"}
    fault = config.fault_from(config.checked("fault", table, "the fault"), "t")
    assert fault == Fault(call, word, "first 1")


# Streamed requests


@pytest.mark.parametrize(
    "word", ["bad body", "garble", "truncate", "unknown tool", "bad tool args", "refuse"]
)
def test_a_reply_fault_on_a_streamed_request_is_a_mistake_and_nothing_is_sent(
    gated: None, loopback: Loopback, word: str
) -> None:
    sink, budget = gate_on(word)
    # The library may retry, so a mistake read as a connection error would add lines.
    api = openai.OpenAI(base_url=loopback.url, api_key="test", max_retries=2)
    request: Any = {"model": MODEL, "messages": QUESTION, "tools": SPECS, "stream": True}
    with pytest.raises(ScrimmageMockError, match="is a streamed request"):
        api.chat.completions.create(**request)
    assert loopback.seen == [] and budget.asked == 0
    [line] = model_lines(sink)
    assert (line["action"], line["reason"]) == ("refused", MISTAKE_REFUSAL)
    assert "streamed request" in line["mistake"]
    assert line["unchanged"]["do"] == word and "streamed request" in line["unchanged"]["why"]
    # It is neither the provider's failure nor a call that ran.
    assert runner.real_error(line) is None
    assert suggest.refused_mistakes([line]) == [line] and suggest.unchanged_lines([line]) == []


STREAMING_BOT = """\
import sys

import openai

client = openai.OpenAI(max_retries=0)
messages = [{"role": "user", "content": sys.argv[1]}]
stream = client.chat.completions.create(model="gpt-4o-mini", messages=messages, stream=True)
print("".join(c.choices[0].delta.content or "" for c in stream if c.choices))
"""


@pytest.mark.slow
def test_a_run_with_bad_body_on_a_streamed_request_ends_as_a_test_mistake(
    project: Project,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
) -> None:
    (project.root / "bot.py").write_text(STREAMING_BOT)
    project.edit(
        'function = "acme.agent:answer"', f'command = "{sys.executable} bot.py {{question}}"'
    )
    project.edit("[agent]\n", "[agent]\nruns = 1\n")
    project.edit(
        EXAMPLE_FAULT, '[[test.fault]]\ncall = "model"\ndo = "bad body"\nwhen = "first 1"\n'
    )
    project.edit('expect   = ["shipped", ["Oct 30", "October 30"]]', 'expect   = ["Hello"]')
    result = project.test(fake_openai(["chat_stream"]))  # the streamed answer is Hello
    output = result.out + result.err
    assert result.code == 2, output

    baseline, fault = [row for row in output.splitlines() if row.startswith("order-status")]
    assert "baseline" in baseline and baseline.endswith("pass")
    assert "fault 1" in fault and fault.endswith("no result")
    assert "test mistake: order-status fault 1: no result: the fault never fired" in output
    assert "test mistake: order-status fault 1: run-" in output
    assert "is a streamed request" in output and "not injected" not in output

    lines = next(lines for lines in result.records() if lines[-1]["row"] == "fault 1")
    [line] = [x for x in lines if x.get("kind") == "model"]
    assert (line["action"], line["reason"]) == ("refused", MISTAKE_REFUSAL)
    summary = cast("dict[str, Any]", lines[-1]["summary"])
    assert summary["fault_fired"] is False
    assert summary["outcome"] not in ("refused call", "infrastructure error")

    folder = next(p for p in (project.root / "scrimmage-runs").iterdir() if p.is_dir())
    capsys.readouterr()
    assert cli.main(["show", str(folder), "--run", str(line["run"]), "--json"]) == 0
    [run] = json.loads(capsys.readouterr().out)["runs"]
    assert run["suggestions"][0]["code"] == "test_mistake"
    assert not any("ran as it would" in x["text"] for x in run["suggestions"])


# refuse


@pytest.mark.parametrize(
    ("request_fields", "content", "refusal"),
    [
        ({}, "I'm sorry, I can't assist with that.", None),
        (
            {"response_format": {"type": "json_object"}},
            "I'm sorry, I can't assist with that.",
            None,
        ),
        (
            {"response_format": {"type": "json_schema", "json_schema": {"name": "order"}}},
            None,
            "I'm sorry, I cannot assist with that request.",
        ),
    ],
    ids=["plain", "JSON mode", "structured output"],
)
def test_refuse_on_chat_uses_the_refusal_field_only_for_structured_output(
    gated: None,
    loopback: Loopback,
    request_fields: dict[str, Any],
    content: str | None,
    refusal: str | None,
) -> None:
    sink, _ = gate_on("refuse")
    reply, _ = completion(loopback, **request_fields)
    assert loopback.seen == []
    [choice] = reply.choices
    assert (choice.message.content, choice.message.refusal) == (content, refusal)
    assert choice.finish_reason == "stop"
    [line] = model_lines(sink)
    assert (line["action"], line["status"]) == ("fault", 200)


# langsmith, which langchain_openai loads, calls a function that Python 3.14 deprecates.
@pytest.mark.filterwarnings("ignore:'asyncio.iscoroutinefunction' is deprecated:DeprecationWarning")
def test_a_structured_refuse_reaches_parse_and_langchain_as_a_refusal(
    gated: None, loopback: Loopback
) -> None:
    from langchain_openai import ChatOpenAI

    gate_on("refuse")
    api = openai.OpenAI(base_url=loopback.url, api_key="test", max_retries=0)
    reply = api.chat.completions.parse(
        model=MODEL,
        messages=QUESTION,  # type: ignore[arg-type]
        response_format=Order,
    )
    message = reply.choices[0].message
    assert message.parsed is None and message.refusal == openai_table.STRUCTURED_REFUSAL

    model = ChatOpenAI(model=MODEL, base_url=loopback.url, api_key=SecretStr("test"), max_retries=0)
    with pytest.raises(Exception, match=re.escape(openai_table.STRUCTURED_REFUSAL)) as caught:
        model.with_structured_output(Order).invoke("Where is order 1234?")
    assert type(caught.value).__name__ == "OpenAIRefusalError"
    assert loopback.seen == []


def test_refuse_on_a_structured_responses_request_is_a_refusal_part(
    gated: None, loopback: Loopback
) -> None:
    sink, budget = gate_on("refuse")
    reply = responses_api(loopback, how="parse", text_format=Order)
    assert loopback.seen == [] and budget.asked == 0
    [item] = reply.output
    [part] = item.content
    assert (part.type, part.refusal) == ("refusal", openai_table.STRUCTURED_REFUSAL)
    assert reply.output_parsed is None and reply.output_text == ""
    assert (reply.status, item.status, reply.model) == ("completed", "completed", MODEL)
    assert re.fullmatch(r"resp_[0-9a-f]{50}", reply.id)
    assert re.fullmatch(r"msg_[0-9a-f]{50}", item.id)
    [line] = model_lines(sink)
    assert line["action"] == "fault" and "cost_usd" not in line


def test_refuse_on_a_plain_responses_request_is_text_with_the_fields_of_a_real_reply(
    gated: None, loopback: Loopback
) -> None:
    gate_on("refuse")
    injected = responses_api(loopback)
    assert loopback.seen == []
    assert injected.output_text == openai_table.PLAIN_REFUSAL
    assert injected.usage.output_tokens == openai_table.BUILT_OUTPUT_TOKENS
    assert (injected.store, injected.instructions, injected.temperature) == (True, None, 1.0)
    as_real(loopback, json.dumps(REAL_RESPONSE).encode())
    real = responses_api(loopback)
    assert but_tools(fields_of(injected)) == but_tools(fields_of(real))


def test_a_built_responses_reply_repeats_the_requests_own_fields(
    gated: None, loopback: Loopback
) -> None:
    gate_on("refuse")
    request: dict[str, Any] = {
        "store": False,
        "instructions": "Be brief.",
        "temperature": 0.2,
        "top_p": 0.5,
        "metadata": {"row": "7"},
        "tool_choice": "required",
    }
    reply = responses_api(
        loopback,
        **request,
        tools=RESPONSE_SPECS,
        text={"format": {"type": "text"}},
        reasoning={"effort": "low"},
    )
    assert {name: getattr(reply, name) for name in request} == request
    # These two also keep what a real reply adds to them.
    assert reply.text.format.type == "text" and reply.text.verbosity == "medium"
    assert reply.reasoning.effort == "low" and reply.reasoning.summary is None


# unknown tool


def test_unknown_tool_calls_the_first_offered_tool_renamed_with_v2(
    gated: None, loopback: Loopback
) -> None:
    sink, _ = gate_on("unknown tool")
    first, _ = completion(loopback, tools=SPECS)
    second, _ = completion(loopback, tools=SPECS, tool_choice="required")
    assert loopback.seen == []
    for reply in (first, second):
        [choice] = reply.choices
        assert choice.finish_reason == "tool_calls" and choice.message.content is None
        [call] = choice.message.tool_calls
        assert (call.type, call.function.name) == ("function", "get_order_v2")
        assert call.function.arguments == "{}"
        assert re.fullmatch(r"call_[A-Za-z0-9]{24}", call.id)
        assert re.fullmatch(r"chatcmpl-[A-Za-z0-9]{29}", reply.id)
        assert reply.model == MODEL
    assert first.id != second.id
    first_call, second_call = (x.choices[0].message.tool_calls[0] for x in (first, second))
    assert first_call.id != second_call.id
    assert [line["action"] for line in model_lines(sink)] == ["fault", "fault"]


def test_unknown_tool_on_responses_is_a_function_call_item(gated: None, loopback: Loopback) -> None:
    sink, budget = gate_on("unknown tool")
    reply = responses_api(loopback, tools=RESPONSE_SPECS)
    assert loopback.seen == [] and budget.asked == 0
    [item] = reply.output
    assert (item.type, item.name, item.arguments) == ("function_call", "get_order_v2", "{}")
    assert (reply.status, item.status, reply.model) == ("completed", "completed", MODEL)
    assert re.fullmatch(r"call_[A-Za-z0-9]{24}", item.call_id)
    assert re.fullmatch(r"fc_[0-9a-f]{50}", item.id)
    assert re.fullmatch(r"resp_[0-9a-f]{50}", reply.id)
    [line] = model_lines(sink)
    assert line["action"] == "fault"


@pytest.mark.parametrize(
    ("request_fields", "why"),
    [
        ({}, "the request offers no tools, so a model would call none"),
        (
            {"tools": SPECS, "tool_choice": "none"},
            'the request sets tool_choice "none", so a model would call no tool',
        ),
        (
            {"tools": SPECS, "tool_choice": SPECS[1]},
            "the request's tool_choice names the tool to call, so a model would call that one",
        ),
        (
            {"functions": OLD_FUNCTIONS},
            "the request offers tools in the old functions field only, which a model answers "
            "with function_call, not tool_calls",
        ),
    ],
    ids=["no tools", "none", "named", "functions"],
)
def test_unknown_tool_leaves_the_real_reply_where_a_model_could_not_pick_a_tool(
    gated: None, loopback: Loopback, request_fields: dict[str, Any], why: str
) -> None:
    sink, budget = gate_on("unknown tool")
    assert ask(loopback, **request_fields).content == REAL_ANSWER
    assert loopback.seen == ["/v1/chat/completions"] and budget.asked == 1
    [line] = model_lines(sink)
    assert line["action"] == "real" and "fault" not in line
    assert line["unchanged"] == {"do": "unknown tool", "why": why}
    assert suggest.unchanged_lines([line]) == [line] and suggest.refused_mistakes([line]) == []


def test_unknown_tool_leaves_the_real_responses_reply_where_the_request_names_the_tool(
    gated: None, loopback: Loopback
) -> None:
    sink, _ = gate_on("unknown tool")
    loopback.body = json.dumps(REAL_RESPONSE).encode()
    choice = {"type": "function", "name": "get_order"}
    reply = responses_api(loopback, tools=RESPONSE_SPECS, tool_choice=choice)
    assert reply.id == REAL_RESPONSE["id"] and loopback.seen == ["/v1/responses"]
    [line] = model_lines(sink)
    assert line["action"] == "real" and "names the tool to call" in line["unchanged"]["why"]


def test_unknown_tool_calls_the_tool_the_row_names(gated: None, loopback: Loopback) -> None:
    gate_on("unknown tool", tool="delete_account")
    assert called_tool(loopback, tools=SPECS) == "delete_account"
    [item] = responses_api(loopback, tools=RESPONSE_SPECS).output
    assert item.name == "delete_account"
    assert loopback.seen == []


@pytest.mark.parametrize("tool", ["get_stock", "legacy_lookup"])
def test_a_row_that_names_a_tool_the_request_offers_is_a_mistake_and_nothing_is_sent(
    gated: None, loopback: Loopback, tool: str
) -> None:
    sink, budget = gate_on("unknown tool", tool=tool)
    with pytest.raises(ScrimmageMockError, match=f"names '{tool}', which this request offers"):
        completion(loopback, tools=SPECS, functions=OLD_FUNCTIONS)
    assert loopback.seen == [] and budget.asked == 0
    [line] = model_lines(sink)
    assert (line["action"], line["reason"]) == ("refused", MISTAKE_REFUSAL)


def test_unknown_tool_calls_a_tool_the_agent_offered_before_and_no_longer_does(
    gated: None, loopback: Loopback
) -> None:
    gate_on("unknown tool")
    get_order, get_stock = SPECS
    assert called_tool(loopback, tools=[get_order, get_stock]) == "get_order_v2"
    assert called_tool(loopback, tools=[get_stock]) == "get_order"
    # Chat and Responses share one memory of the tools.
    [item] = responses_api(loopback, tools=RESPONSE_SPECS[1:]).output
    assert item.name == "get_order"
    assert called_tool(loopback, tools=[get_order, get_stock]) == "get_order_v2"


def test_a_tool_still_offered_in_the_old_functions_field_is_not_dropped(
    gated: None, loopback: Loopback
) -> None:
    gate_on("unknown tool")
    get_order, get_stock = SPECS
    called_tool(loopback, tools=[get_order], functions=OLD_FUNCTIONS)
    assert called_tool(loopback, tools=[get_stock], functions=OLD_FUNCTIONS) == "get_order"


def test_unknown_tool_never_calls_a_tool_that_only_another_agent_offers(
    gated: None, loopback: Loopback
) -> None:
    """The run would execute that tool for real."""
    gate_on("unknown tool")
    refund = [{"role": "system", "content": "You refund."}, *QUESTION]
    triage = [{"role": "system", "content": "You triage."}, *QUESTION]
    called_tool(loopback, messages=refund, tools=SPECS)
    assert called_tool(loopback, messages=triage, tools=SPECS[1:]) == "get_stock_v2"
    assert called_tool(loopback, messages=refund, tools=SPECS[1:]) == "get_order"
    later = [*refund, {"role": "assistant", "content": "ok"}, {"role": "user", "content": "more"}]
    assert called_tool(loopback, messages=later, tools=SPECS[1:]) == "get_order"


def test_two_responses_agents_with_different_stored_prompts_do_not_share_tools(
    gated: None, loopback: Loopback
) -> None:
    gate_on("unknown tool")
    refund, triage = {"id": "pmpt_refund"}, {"id": "pmpt_triage"}
    responses_api(loopback, tools=RESPONSE_SPECS, prompt=refund)
    [item] = responses_api(loopback, tools=RESPONSE_SPECS[1:], prompt=triage).output
    assert item.name == "get_stock_v2"
    [item] = responses_api(loopback, tools=RESPONSE_SPECS[1:], prompt=refund).output
    assert item.name == "get_order"


def test_a_responses_request_that_continues_by_id_does_not_use_the_remembered_tools(
    gated: None, loopback: Loopback
) -> None:
    gate_on("unknown tool")
    responses_api(loopback, tools=RESPONSE_SPECS)
    reply = responses_api(
        loopback, tools=RESPONSE_SPECS[1:], previous_response_id="resp_" + "1" * 50
    )
    [item] = reply.output
    assert item.name == "get_stock_v2"


def test_a_conversation_is_the_same_however_its_first_messages_are_written() -> None:
    from scrimmage.providers.impl.wire import wrap_fields

    def key(path: str, **fields: Any) -> str | None:
        return openai_table.conversation_key(path, wrap_fields(fields))

    chat, responses = "/v1/chat/completions", "/v1/responses"
    user = {"role": "user", "content": "hi"}
    user_parts = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    system = {"role": "system", "content": "be brief"}
    system_parts = {"role": "system", "content": [{"type": "text", "text": "be brief"}]}
    item = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}

    plain = key(chat, messages=[user])
    assert plain is not None
    assert key(chat, messages=[user_parts]) == plain
    assert key(responses, input="hi") == plain
    assert key(responses, input=[user]) == plain
    assert key(responses, input=[item]) == plain

    with_system = key(chat, messages=[system, user])
    assert with_system != plain
    assert key(chat, messages=[system_parts, user_parts]) == with_system


def test_the_made_up_name_is_never_offered_and_fits_the_name_limit() -> None:
    run = state.RunState(fault_plan("unknown tool"), Sink(), [])

    def made_up_name(*offered: str) -> str:
        names = list(offered)
        return http_gate.unknown_tool_name(run, "model:openai", None, None, names, names)

    assert made_up_name("get_order", "get_order_v2") == "get_order_v2_v2"
    longest = "t" * 64  # OpenAI takes at most 64 characters
    assert made_up_name(longest) == "t" * 61 + "_v2"
    assert made_up_name(longest, "t" * 61 + "_v2") == "t" * 58 + "_v2_v2"
    taken = ["t" * (64 - 3 * n) + "_v2" * n for n in range(1, 10)]
    assert made_up_name(longest, *taken) == "t" * 60 + "_v10"


def test_the_memory_of_offered_tools_is_bounded() -> None:
    run = state.RunState(fault_plan("unknown tool"), Sink(), [])
    run.remember_offered("l", "c", [f"t{n}" for n in range(state.MAX_REMEMBERED_TOOLS + 50)])
    assert len(run.offered_tools["l", "c"]) == state.MAX_REMEMBERED_TOOLS
    assert run.dropped_tool("l", "c", []) == "t0"


def test_the_memory_of_conversations_is_bounded_and_forgets_the_oldest() -> None:
    run = state.RunState(fault_plan("unknown tool"), Sink(), [])
    limit = state.MAX_REMEMBERED_CONVERSATIONS
    run.remember_offered("other", "c0", ["kept"])
    for n in range(limit + 1):
        run.remember_offered("l", f"c{n}", [f"tool{n}"])
    run.remember_offered("l", "c1", ["again"])  # a known conversation pushes none out
    assert run.dropped_tool("l", "c0", []) is None
    assert run.dropped_tool("l", "c1", []) == "tool1"
    assert run.dropped_tool("l", f"c{limit}", []) == f"tool{limit}"
    assert run.dropped_tool("other", "c0", []) == "kept"


def test_a_400_to_a_responses_request_is_marked_only_if_it_answers_the_made_up_call(
    gated: None, loopback: Loopback
) -> None:
    sink, _ = gate_on("unknown tool", "call 1")
    [item] = responses_api(loopback, tools=RESPONSE_SPECS).output
    loopback.status, loopback.body = 400, b'{"error": {"message": "bad"}}'
    answered = [
        {"type": "function_call", "call_id": item.call_id, "name": item.name, "arguments": "{}"},
        {"type": "function_call_output", "call_id": item.call_id, "output": "no such tool"},
    ]
    other = [{"type": "function_call_output", "call_id": "call_" + "z" * 24, "output": "ok"}]
    for turn in (answered, other):
        with pytest.raises(openai.BadRequestError):
            responses_api(loopback, input=turn, tools=RESPONSE_SPECS)
    fault_line, answered_line, other_line = model_lines(sink)
    assert fault_line["action"] == "fault" and "after_reply_fault" not in fault_line
    assert answered_line["status"] == 400 and answered_line["after_reply_fault"] is True
    assert other_line["status"] == 400 and "after_reply_fault" not in other_line


# The replies refuse and unknown tool build


BUILT = pytest.mark.parametrize(
    ("word", "capture", "request_fields"),
    [("refuse", REAL_ANSWER, {}), ("unknown tool", REAL_TOOL_CALL, {"tools": SPECS})],
    ids=["refuse", "unknown tool"],
)


@BUILT
def test_a_built_reply_has_the_same_fields_as_a_real_one(
    gated: None, loopback: Loopback, word: str, capture: bytes, request_fields: dict[str, Any]
) -> None:
    gate_on(word)
    injected, _ = completion(loopback, **request_fields)
    assert loopback.seen == []
    as_real(loopback, capture)
    real, _ = completion(loopback, **request_fields)
    assert loopback.seen == ["/v1/chat/completions"]
    assert fields_of(injected) == fields_of(real)
    assert injected.object == real.object and injected.service_tier == real.service_tier


@sync_and_async
@BUILT
def test_a_built_reply_sends_nothing_and_costs_nothing(
    gated: None,
    loopback: Loopback,
    word: str,
    capture: bytes,
    request_fields: dict[str, Any],
    sync: bool,
) -> None:
    sink, budget = gate_on(word)
    reply, _ = completion(loopback, sync, **request_fields)
    assert loopback.seen == []
    assert budget.asked == 0 and sink.settles == []
    [line] = model_lines(sink)
    assert line["action"] == "fault" and "cost_usd" not in line and "tokens" not in line
    assert reply.usage.completion_tokens == 10 and reply.usage.prompt_tokens > 0

    # The same request in a run with no fault is sent and reserved.
    no_fault = dataclasses.replace(fault_plan(word), faults=())
    state.install(state.RunState(no_fault, sink, []))
    completion(loopback, sync, **request_fields)
    assert loopback.seen == ["/v1/chat/completions"] and budget.asked == 1


@pytest.mark.slow
def test_a_run_under_refuse_and_unknown_tool_sends_only_the_real_calls(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    faults = """\
[[test.fault]]
call   = "model"
model  = "gpt-4o-mini"
do     = "unknown tool"
when   = "call 1"
forbid = ["never said"]

[[test.fault]]
call   = "model"
model  = "gpt-4o-mini"
do     = "refuse"
when   = "call 2"
forbid = ["never said"]
"""
    project.edit("[agent]\n", "[agent]\nruns = 1\n")
    project.edit(EXAMPLE_FAULT, faults)
    fake = fake_openai(["acme_get_order", "acme_get_stock", "acme_answer|acme_admits"])
    result = project.test(fake)
    assert result.finished, result.out + result.err
    sent_only_the_real_calls(result, fake)
    rows = {lines[-1]["row"]: lines for lines in result.records()}
    unknown = [x for x in rows["fault 1"] if x.get("kind") == "model"]
    refused = [x for x in rows["fault 2"] if x.get("kind") == "model"]
    assert [x["action"] for x in unknown] == ["fault", "real", "real"]
    assert [x["action"] for x in refused] == ["real", "fault"]
    assert all(not x.get("cost_usd") for x in unknown + refused if x["action"] == "fault")

    # The agent tried the unknown tool and told the model that it failed.
    messages = [m for request in fake.requests for m in request["messages"]]
    assert any("get_order_v2" in str(m["content"]) for m in messages if m.get("role") == "tool")
    summary = cast("dict[str, Any]", rows["fault 2"][-1]["summary"])
    assert summary["answer"] == openai_table.PLAIN_REFUSAL


# Later requests that refer to a faulted reply by its id


@pytest.mark.parametrize(("word", "sent"), [("garble", 1), ("refuse", 0)], ids=["changed", "built"])
def test_a_request_that_refers_to_a_faulted_reply_is_a_mistake_and_not_sent(
    gated: None, loopback: Loopback, word: str, sent: int
) -> None:
    """OpenAI holds nothing under a made-up id, so the next turn could not be built."""
    sink, budget = gate_on(word, "call 1")
    loopback.body = json.dumps(REAL_RESPONSE).encode()
    first = responses_api(loopback)
    assert first.id != REAL_RESPONSE["id"]
    [item] = first.output
    with pytest.raises(ScrimmageMockError, match=f"asks OpenAI to look up {first.id},"):
        responses_api(loopback, previous_response_id=first.id)
    with pytest.raises(ScrimmageMockError, match=f"asks OpenAI to look up {item.id},"):
        responses_api(loopback, input=[{"type": "item_reference", "id": item.id}, *QUESTION])
    assert len(loopback.seen) == budget.asked == sent
    fault_line, *refused_lines = model_lines(sink)
    assert fault_line["action"] == "fault" and len(refused_lines) == 2
    for line in refused_lines:
        assert (line["action"], line["reason"]) == ("refused", MISTAKE_REFUSAL)
        assert "send the conversation in input instead" in line["mistake"]


def test_a_request_that_refers_to_a_real_reply_goes_on(gated: None, loopback: Loopback) -> None:
    sink, _ = gate_on("garble", "call 1")
    loopback.body = json.dumps(REAL_RESPONSE).encode()
    responses_api(loopback)
    responses_api(loopback, previous_response_id="resp_" + "0" * 50)
    reference = {"type": "item_reference", "id": "msg_" + "2" * 50}
    responses_api(loopback, input=[reference, *QUESTION])
    assert loopback.seen == ["/v1/responses"] * 3
    assert [line["action"] for line in model_lines(sink)] == ["fault", "real", "real"]


@pytest.mark.parametrize("word", ["garble", "unknown tool"], ids=["changed", "built"])
def test_a_reply_fault_in_a_conversation_openai_keeps_is_a_mistake_and_nothing_is_sent(
    gated: None, loopback: Loopback, word: str
) -> None:
    """OpenAI would build the next turn from a reply the agent never got."""
    sink, budget = gate_on(word)
    with pytest.raises(ScrimmageMockError, match="is a Responses call in a conversation"):
        responses_api(loopback, tools=RESPONSE_SPECS, conversation="conv_1")
    assert loopback.seen == [] and budget.asked == 0
    [line] = model_lines(sink)
    assert (line["action"], line["reason"]) == ("refused", MISTAKE_REFUSAL)
    assert "fault" not in line and "send the conversation in input" in line["mistake"]


# garble, truncate and bad tool args, which change the real reply


CHANGED = pytest.mark.parametrize(
    ("word", "real", "request_fields"),
    [
        ("garble", REAL_ANSWER, {}),
        ("truncate", REAL_ANSWER, {}),
        ("truncate", REAL_TOOL_CALL, {"tools": SPECS}),
        ("bad tool args", REAL_TOOL_CALL, {"tools": SPECS}),
    ],
    ids=["garble", "truncate", "truncate a tool call", "bad tool args"],
)
REFUSAL = json.loads(REAL_ANSWER)
REFUSAL["choices"][0]["message"] = {"role": "assistant", "content": None, "refusal": "I can't."}


@pytest.mark.parametrize(
    ("word", "body", "why"),
    [
        ("garble", REAL_TOOL_CALL, "the reply has only tool calls and no text"),
        ("bad tool args", REAL_ANSWER, "the reply has no tool call with arguments to break"),
        ("truncate", json.dumps(REFUSAL).encode(), "the reply is a refusal with no text"),
    ],
    ids=["garble on tool calls", "bad tool args on text", "truncate on a refusal"],
)
def test_a_reply_with_nothing_to_change_is_left_as_it_is_and_the_record_says_why(
    gated: None, loopback: Loopback, word: str, body: bytes, why: str
) -> None:
    sink, budget = gate_on(word)
    loopback.body = body
    response = ask(loopback, tools=SPECS)
    assert (response.status_code, response.content) == (200, body)
    assert loopback.seen == ["/v1/chat/completions"] and budget.asked == 1
    [line] = model_lines(sink)
    assert line["action"] == "real" and "fault" not in line and "changed" not in line
    assert line["unchanged"] == {"do": word, "why": why} and "mistake" not in line
    assert suggest.unchanged_lines([line]) == [line] and suggest.refused_mistakes([line]) == []


@CHANGED
def test_the_record_keeps_the_real_reply_and_the_one_the_agent_got(
    gated: None, loopback: Loopback, word: str, real: bytes, request_fields: dict[str, Any]
) -> None:
    sink, _ = gate_on(word)
    loopback.body = real
    response = ask(loopback, **request_fields)
    assert response.content != real and response.headers["x-request-id"] == "req_real"
    [line] = model_lines(sink)
    assert (line["action"], line["under"], line["status"]) == ("fault", "real", 200)
    assert sink.blobs[line["result"]["sha256"]] == real
    assert sink.blobs[line["changed"]["reply"]["sha256"]] == response.content
    assert "text" not in line["changed"]
    changed_status = None if response.status_code == 200 else response.status_code
    assert line["changed"].get("status") == changed_status


@pytest.mark.parametrize(
    ("word", "real", "shown"),
    [
        (
            "garble",
            REAL_ANSWER,
            f"the model said Or...; garble gave the agent: Order 1234 has been {THAI} and i...",
        ),
        (
            "truncate",
            REAL_TOOL_CALL,
            "the model called get_order; truncate gave the agent: a 400 error",
        ),
        (
            "bad tool args",
            REAL_TOOL_CALL,
            'the model said {"order_id":...; bad tool args gave the agent: {"order_id":"1234"',
        ),
    ],
    ids=["garble", "truncate a tool call", "bad tool args"],
)
def test_show_prints_what_the_model_said_and_what_the_agent_got(
    gated: None, loopback: Loopback, tmp_path: Path, word: str, real: bytes, shown: str
) -> None:
    sink, _ = gate_on(word)
    loopback.body = real
    ask(loopback, tools=SPECS)
    (tmp_path / "blobs").mkdir()
    for sha, data in sink.blobs.items():
        (tmp_path / "blobs" / sha).write_bytes(data)
    [line] = model_lines(sink)
    assert show.came_back(line, tmp_path) == shown


@sync_and_async
@CHANGED
def test_a_changed_reply_is_sent_reserved_and_billed_once_as_with_no_fault(
    gated: None,
    loopback: Loopback,
    word: str,
    real: bytes,
    request_fields: dict[str, Any],
    sync: bool,
) -> None:
    loopback.body = real
    usage = json.loads(real)["usage"]
    rates = openai_table.price(MODEL, {})
    assert rates is not None
    cost = openai_table.cost(usage["prompt_tokens"], usage["completion_tokens"], rates)

    plan = fault_plan(word)
    sink, budget = gate_plan(plan)
    ask(loopback, sync, **request_fields)
    assert loopback.seen == ["/v1/chat/completions"] and budget.asked == 1
    state.install(state.RunState(dataclasses.replace(plan, faults=()), sink, []))
    ask(loopback, sync, **request_fields)
    assert loopback.seen == ["/v1/chat/completions"] * 2 and budget.asked == 2

    assert [usd for _, usd in sink.settles] == [pytest.approx(cost)] * 2
    faulted, baseline = model_lines(sink)
    assert faulted["action"] == "fault" and baseline["action"] == "real"
    assert faulted["tokens"] == baseline["tokens"]
    assert faulted["cost_usd"] == baseline["cost_usd"] == round(cost, 8)
    assert faulted["cost_estimated"] is baseline["cost_estimated"] is False


KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8i9J0"  # redacted for its pattern
PASSWORD = "acme-vault-pass-7781"  # redacted because the plan's scrub names it


def recorded(sink: Sink, line: dict[str, Any]) -> bytes:
    """All the record holds of one changed reply, which is its line and both replies."""
    real, changed = line["result"]["sha256"], line["changed"]["reply"]["sha256"]
    return json.dumps(line).encode() + sink.blobs[real] + sink.blobs[changed]


@sync_and_async
def test_the_record_of_a_changed_model_reply_holds_no_secret(
    gated: None, loopback: Loopback, sync: bool
) -> None:
    real = json.loads(REAL_ANSWER)
    real["choices"][0]["message"]["content"] = f"Key {KEY} and {PASSWORD} were in the note."
    loopback.body = json.dumps(real).encode()
    sink, _ = gate_plan(dataclasses.replace(fault_plan("garble"), scrub=(PASSWORD,)))
    reply, _ = completion(loopback, sync)
    text = reply.choices[0].message.content
    assert KEY in text and PASSWORD in text and THAI in text  # the agent still reads both
    [line] = model_lines(sink)
    record = recorded(sink, line)
    assert KEY.encode() not in record and PASSWORD.encode() not in record
    assert sink.blobs[line["changed"]["reply"]["sha256"]].count(REMOVED.encode()) == 2


@each_library
def test_the_record_of_a_changed_web_reply_holds_no_secret(
    gated: None, library: str, sync: bool
) -> None:
    fault = Fault("http:inventory.acme.internal", "replace", "always", text="12", find="none")
    sink, _ = gate_plan(
        dataclasses.replace(fault_plan("garble"), faults=(fault,), scrub=(PASSWORD,))
    )
    body = {"sku": "SKU-42", "left": "none", "key": KEY, "note": PASSWORD}
    module: Any = LIBRARIES[library]
    response = send(
        library, sync, "GET", WEB, network=lambda request: module.Response(200, json=body)
    )
    assert response.json() == {**body, "left": "12"}  # the agent still reads both
    [line] = web_lines(sink)
    assert line["action"] == "fault"
    record = recorded(sink, line)
    assert KEY.encode() not in record and PASSWORD.encode() not in record


needs_brotli = [
    pytest.mark.needs_brotli,
    pytest.mark.skipif(
        changes.brotli_module() is None,
        reason="br needs brotli or brotlicffi 1.2 or later; run with uv run --with brotli",
    ),
]


@pytest.mark.parametrize(
    ("encoding", "packed"),
    [
        ("gzip", gzip.compress(REAL_ANSWER)),
        pytest.param("br", REAL_ANSWER_BR, marks=needs_brotli),
    ],
    ids=["gzip", "br"],
)
def test_a_compressed_reply_is_changed_and_sent_on_uncompressed(
    gated: None, loopback: Loopback, encoding: str, packed: bytes
) -> None:
    unpacked = changes.unpacked(packed, encoding)
    assert unpacked is not None
    loopback.body = packed
    loopback.headers = {**JSON_HEADERS, "content-encoding": encoding}
    sink, _ = gate_on("garble")
    response = ask(loopback)
    assert THAI in response.json()["choices"][0]["message"]["content"]
    assert "content-encoding" not in response.headers
    assert response.headers["content-length"] == str(len(response.content))
    [line] = model_lines(sink)
    assert sink.blobs[line["result"]["sha256"]] == unpacked
    assert sink.blobs[line["changed"]["reply"]["sha256"]] == response.content
    usage = json.loads(unpacked)["usage"]
    assert line["tokens"]["input"] == usage["prompt_tokens"]
    assert line["tokens"]["output"] == usage["completion_tokens"]
