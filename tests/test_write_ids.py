"""Every kind of call keeps a hash of the ids in its arguments and never the ids themselves.

Scrimmage compares the hashes to find a write that follows a failed read of the same thing.
"""

import json
from typing import Any

import httpx2
import pytest
import requests
import urllib3.connection

import test_agents_gate as agents
import test_langgraph as langgraph
from conftest import ACME, Project
from fakes.web_server import Web
from scrimmage import http_gate, mcp_gate, state, tool_gate
from scrimmage.config import Fault, ModelHost
from scrimmage.decide import Call
from scrimmage.linked_values import HASH_CHARS, digest
from scrimmage.plan import Plan
from test_http_gate import Budget
from test_record_lines import schema_errors
from test_urllib3_gate import Sink, clean, patch_urllib3, web

__all__ = ["clean", "web"]  # the fixtures, used by name

KEY = "run-key-one"
WRITES = ("tool:refund_order",)
MODEL_HOST = ModelHost("gateway.acme.internal", "openai")
ORDER_1234 = [{"key": "order_id", "h": digest("1234", KEY)}]
ORDER_A1234 = {"key": "path", "h": digest("a1234", KEY)}
ORDER_B5678 = {"key": "path", "h": digest("b5678", KEY)}
SECRET = "teamsecret99value"
SECRET_WITH_SLASHES = "team/secret99/value"
GITHUB_TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


def start_run(
    writes: tuple[str, ...] = WRITES,
    faults: tuple[Fault, ...] = (),
    scrub: tuple[str, ...] = (),
    key: str = KEY,
) -> Sink:
    """Start a run and gate the web libraries. The result keeps the lines of its record."""
    real = ("tool:*", "mcp:docs/fetch")
    plan = Plan(
        "run-1", "t", "row", (), faults, (), real, 60.0,
        writes=writes, scrub=scrub, ids_key=key, model_hosts=(MODEL_HOST,),
    )  # fmt: skip
    sink = Sink()
    run = state.RunState(plan, sink, [])
    state.install(run)
    http_gate.patch(httpx2, http_gate.Context(run, Budget(), sink, print))
    patch_urllib3(sink)
    return sink


def get_order(order_id: str, note: str = "") -> str:
    return "shipped"


def ask(message: str) -> str:
    return "ok"


def order_ids(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ids of the only get_order call in a record."""
    (line,) = [line for line in lines if line.get("call") == "tool:get_order"]
    return line["ids"]


# Tools.


def test_a_tool_line_holds_a_hash_of_the_id_and_nothing_of_the_free_text() -> None:
    sink = start_run()
    tool_gate.gate(get_order, "get_order")("1234", note="two words and a number 5678")
    (line,) = sink.calls()
    assert line["ids"] == ORDER_1234
    assert schema_errors(line) == []
    # The schema has no place for the value itself.
    assert schema_errors({**line, "ids": [{**ORDER_1234[0], "value": "1234"}]}) != []


def test_a_line_has_no_ids_without_a_writes_setting_or_without_an_id() -> None:
    sink = start_run(writes=())
    tool_gate.gate(get_order, "get_order")("1234")
    (line,) = sink.calls()
    assert "ids" not in line

    sink = start_run()
    tool_gate.gate(ask, "ask")("Please move me to seat 18A and confirm the seat.")
    (line,) = sink.calls()
    assert "ids" not in line


def test_a_failed_call_keeps_the_ids_of_its_arguments() -> None:
    sink = start_run(faults=(Fault("tool:get_order", "error", "always"),))
    with pytest.raises(RuntimeError):
        tool_gate.gate(get_order, "get_order")("1234")
    (line,) = sink.calls()
    assert line["action"] == "fault"
    assert line["ids"] == ORDER_1234


def test_an_mcp_line_holds_the_ids_of_its_arguments() -> None:
    sink = start_run()
    run = state.current()
    assert run is not None
    gate = mcp_gate.Gate(run, None, print)
    call = Call("mcp", "mcp:docs/fetch", "fetch")
    run.finish(mcp_gate.decided(gate, run, call, {"doc_id": "DOC-1234", "query": "refunds"}))
    (line,) = sink.calls()
    assert line["ids"] == [{"key": "doc_id", "h": digest("doc-1234", KEY)}]


@pytest.mark.slow
def test_a_langchain_tool_line_holds_ids(project: Project, fake_openai: Any) -> None:
    langgraph.graph(project, fault="")
    project.edit("parallel = 1", f"parallel = 1\nwrites = {json.dumps(WRITES)}")
    result = project.test(fake_openai(ACME))
    assert result.code == 0, result.out + result.err
    (order,) = order_ids(langgraph.row(result, "baseline"))
    assert order["key"] == "order_id"
    # The run made its own key, so this is not the hash that anyone could make.
    assert len(order["h"]) == HASH_CHARS
    assert order["h"] != digest("1234")


@pytest.mark.slow
def test_an_agents_sdk_tool_line_holds_ids(project: Project, fake_openai: Any) -> None:
    agents.bot(project)
    project.edit("parallel = 1", f"parallel = 1\nwrites = {json.dumps(WRITES)}")
    result = project.test(fake_openai([], responses=agents.TURNS))
    assert result.code == 0, result.out + result.err
    lines = agents.row(result, "baseline")
    (order,) = order_ids(lines)
    assert order["key"] == "order_id"
    assert len(order["h"]) == HASH_CHARS
    assert order["h"] != digest("1234")
    assert [schema_errors(line) for line in lines] == [[]] * len(lines)


# Web requests.


def test_every_web_library_keeps_the_same_ids_for_the_same_address(web: Web) -> None:
    sink = start_run()
    path = "/v2/orders/A1234/items?page=2024"
    httpx2.get(web.url(path))
    requests.get(web.url(path), timeout=5)
    connection = urllib3.connection.HTTPConnection("127.0.0.1", web.port, timeout=5)
    connection.request("GET", path)
    connection.getresponse().read()
    connection.close()
    assert [line["ids"] for line in sink.calls()] == [[ORDER_A1234]] * 3


def test_a_model_request_keeps_no_ids() -> None:
    sink = start_run()
    body = {"model": "gpt-5", "messages": [{"role": "user", "content": "order A1234"}]}
    with httpx2.Client(
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json={}))
    ) as client:
        client.post(f"https://{MODEL_HOST.host}/v1/orders/A1234/chat/completions", json=body)
    (line,) = sink.calls()
    assert line["kind"] == "model"
    assert "ids" not in line


# Secrets.


@pytest.mark.parametrize(
    "written",
    [
        SECRET,
        SECRET.upper(),
        "team%73ecret99VALUE",
        SECRET_WITH_SLASHES.upper(),
        "TEAM%2Fsecret99%2Fvalue",
        GITHUB_TOKEN,
    ],
)
def test_a_secret_in_a_web_address_is_never_hashed(written: str, web: Web) -> None:
    sink = start_run(scrub=(SECRET, SECRET_WITH_SLASHES))
    httpx2.get(web.url(f"/orders/A1234/{written}/B5678"))
    (line,) = sink.calls()
    assert line["ids"] == [ORDER_A1234, ORDER_B5678]
    assert line["ids_cut"] is True  # says that a value was left out


def test_a_secret_in_the_arguments_of_a_tool_is_never_hashed() -> None:
    sink = start_run(scrub=(SECRET,))
    tool_gate.gate(get_order, "get_order")(SECRET)
    (line,) = sink.calls()
    assert "ids" not in line
    assert line["ids_cut"] is True


def test_a_value_has_one_hash_in_a_run_and_another_in_the_next() -> None:
    hashes: list[str] = []
    for key in ("run-key-one", "run-key-two"):
        sink = start_run(key=key)
        tool_gate.gate(get_order, "get_order")("1234")
        tool_gate.gate(get_order, "get_order")("1234")
        first, second = [line["ids"][0]["h"] for line in sink.calls()]
        assert first == second
        hashes.append(first)
    assert hashes[0] != hashes[1]
