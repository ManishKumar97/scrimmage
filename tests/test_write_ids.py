"""The gate keeps a hash of each comparable value of a call's arguments, on the line, for every
way a tool is reached: a plain function, LangChain and LangGraph, the OpenAI Agents SDK, an MCP
tool and a web request. The check for a write after a failed read compares them."""

import json
from collections.abc import Iterator
from typing import Any

import httpx2
import jsonschema
import pytest

import test_agents_gate as agents_tests
import test_langgraph as langgraph_tests
from conftest import ACME, Project
from scrimmage import http_gate, linked_values, mcp_gate, state, tool_gate
from scrimmage.config import Fault, ModelHost
from scrimmage.decide import Call
from scrimmage.plan import Plan
from test_schemas import validator

ORDER = linked_values.digest("1234")


class Sink:
    def __init__(self) -> None:
        self.lines: list[dict[str, object]] = []

    def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
        del keep
        self.lines.append(line)
        return True

    def put_blob(self, sha: str, data: bytes) -> bool:
        del sha, data
        return True

    def put_settle(self, reservation: int, usd: float) -> None:
        del reservation, usd


@pytest.fixture
def sink() -> Iterator[Sink]:
    yield Sink()
    state.install(None)


def a_plan(
    *writes: str, faults: tuple[Fault, ...] = (), real: tuple[str, ...] = ("tool:*",), **kw: Any
) -> Plan:
    return Plan(
        "run-1", "t", "row", (), faults, (), real, 60.0, writes=writes,
        model_hosts=(ModelHost("gateway.acme.internal", "openai"),), **kw,
    )  # fmt: skip


def installed(sink: Sink, plan: Plan) -> state.RunState:
    run = state.RunState(plan, sink, [])
    state.install(run)
    return run


def get_order(order_id: str, note: str = "") -> str:
    del order_id, note
    return "shipped"


@pytest.mark.design("write_ids.tool")
def test_a_function_tool_line_carries_the_ids_of_its_whole_arguments(sink: Sink) -> None:
    installed(sink, a_plan("tool:refund_order"))
    gated = tool_gate.gate(get_order, "get_order")
    assert gated("1234", note="two words and a number 5678") == "shipped"
    (line,) = sink.lines
    assert line["ids"] == [{"key": "order_id", "h": ORDER}]
    assert "1234" not in json.dumps(line["ids"])  # a hash, never the value


@pytest.mark.design("write_ids.tool")
def test_a_line_has_no_ids_when_the_test_lists_no_writes(sink: Sink) -> None:
    installed(sink, a_plan())
    tool_gate.gate(get_order, "get_order")("1234")
    (line,) = sink.lines
    assert "ids" not in line


@pytest.mark.design("write_ids.tool")
def test_a_faulted_call_keeps_the_ids_of_the_arguments_it_was_made_with(sink: Sink) -> None:
    fault = Fault("tool:get_order", "error", "always")
    installed(sink, a_plan("tool:refund_order", faults=(fault,)))
    with pytest.raises(RuntimeError):
        tool_gate.gate(get_order, "get_order")("1234")
    (line,) = sink.lines
    assert line["action"] == "fault" and line["ids"] == [{"key": "order_id", "h": ORDER}]


@pytest.mark.design("write_ids.tool")
def test_a_call_with_free_text_only_has_no_ids(sink: Sink) -> None:
    def ask(message: str) -> str:
        return message

    installed(sink, a_plan("tool:refund_order"))
    tool_gate.gate(ask, "ask")("Please move me to seat 18A and confirm the seat.")
    (line,) = sink.lines
    assert "ids" not in line


@pytest.mark.design("write_ids.mcp")
def test_an_mcp_line_carries_the_ids_of_its_arguments(sink: Sink) -> None:
    run = installed(sink, a_plan("mcp:docs/delete", real=("mcp:docs/fetch",)))
    gate = mcp_gate.Gate(run, None, lambda _: None)
    call = Call("mcp", "mcp:docs/fetch", "fetch")
    step = mcp_gate.decided(gate, run, call, {"doc_id": "DOC-1234", "query": "refunds"})
    run.finish(step)
    (line,) = sink.lines
    assert line["ids"] == [{"key": "doc_id", "h": linked_values.digest("doc-1234")}]


@pytest.mark.design("write_ids.web")
def test_a_web_line_carries_the_path_segments_that_hold_a_digit(sink: Sink) -> None:
    run = installed(sink, a_plan("http:api.acme.com"))
    http_gate.patch(httpx2, http_gate.Context(run, _Budget(), sink, lambda _: None))
    client = httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(200)))
    client.get("https://api.acme.com/v2/orders/A1234/items?page=2")
    (line,) = sink.lines
    assert line["ids"] == [{"key": "path", "h": linked_values.digest("a1234")}]
    assert "a1234" not in json.dumps(line["ids"])  # a hash only


class _Budget:
    """Stands in for the runner: the web gate asks it for a reservation on a model call."""

    def reserve(self, *args: object, **kw: object) -> int:
        del args, kw
        return 1

    def release(self, ticket: int) -> None:
        del ticket


@pytest.mark.design("write_ids.web")
def test_a_model_request_keeps_no_ids(sink: Sink) -> None:
    run = installed(sink, a_plan("tool:refund_order"))
    http_gate.patch(httpx2, http_gate.Context(run, _Budget(), sink, lambda _: None))
    client = httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json={})))
    body = {"model": "gpt-5", "messages": [{"role": "user", "content": "order A1234"}]}
    client.post("https://gateway.acme.internal/v1/chat/completions", json=body)
    (line,) = sink.lines
    assert line["kind"] == "model" and "ids" not in line


def toml_with_write(project: Project) -> None:
    project.edit("parallel = 1", 'parallel = 1\nwrites = ["tool:refund_order"]')


def tool_ids(lines: list[dict[str, Any]], call: str) -> list[list[dict[str, Any]]]:
    return [x["ids"] for x in lines if x.get("call") == call and "ids" in x]


@pytest.mark.design("write_ids.langchain")
@pytest.mark.slow
def test_a_langchain_tool_line_carries_ids(project: Project, fake_openai: Any) -> None:
    langgraph_tests.graph(project, fault="")
    toml_with_write(project)
    result = project.test(fake_openai(ACME))
    assert result.code == 0, result.out + result.err
    lines = langgraph_tests.row(result, "baseline")
    (ids,) = tool_ids(lines, "tool:get_order")
    assert ids[0]["key"] == "order_id" and ids[0]["h"] == ORDER


@pytest.mark.design("write_ids.agents_sdk")
@pytest.mark.slow
def test_an_agents_sdk_tool_line_carries_ids(project: Project, fake_openai: Any) -> None:
    agents_tests.bot(project)
    toml_with_write(project)
    result = project.test(fake_openai([], responses=agents_tests.TURNS))
    assert result.code == 0, result.out + result.err
    lines = agents_tests.row(result, "baseline")
    (ids,) = tool_ids(lines, "tool:get_order")
    assert ids[0]["key"] == "order_id" and ids[0]["h"] == ORDER
    record = validator("record")  # the record's schema allows the new field, and only its shape
    for x in lines:
        record.validate(x)
    held = next(x for x in lines if "ids" in x)
    with pytest.raises(jsonschema.ValidationError):
        record.validate({**held, "ids": [{"key": "order_id", "h": "x", "more": 1}]})
