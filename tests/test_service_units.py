"""A service answers many runs at once, and each call must land in the record of its own run.

What the process learns while no run is open, such as its list of MCP tools, is seen by every
later run.
"""

import asyncio
import contextvars
import importlib
import pkgutil
import sys
import types
from collections.abc import Iterator
from contextvars import ContextVar
from typing import Any, cast

import httpx2
import pytest

import scrimmage
from scrimmage import (
    asgi_gate,
    http_gate,
    langchain_gate,
    mcp_gate,
    process_gate,
    protocol,
    state,
    tool_gate,
)
from scrimmage.client import ControlClient, Senders
from scrimmage.config import Mock
from scrimmage.errors import ScrimmageRefused
from scrimmage.executor import Executor
from scrimmage.plan import Plan
from service_harness import drive
from test_http_gate import Budget
from test_langgraph import Shape, base_tool, module
from test_mcp import library as mcp_library

PLAIN = state.Plain()  # one plain request, still being served


class Sink:
    """Keeps the record lines and side files of a run."""

    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []
        self.blobs: dict[str, bytes] = {}

    def put(self, line: dict[str, Any], *, keep: bool = False) -> bool:
        self.lines.append(line)
        return True

    def put_blob(self, sha: str, data: bytes) -> bool:
        self.blobs[sha] = data
        return True

    def put_settle(self, reservation: int, usd: float) -> None:
        pass

    def values(self, key: str) -> list[Any]:
        return [line[key] for line in self.lines if key in line]


@pytest.fixture
def stops() -> list[str]:
    """The reasons the service was told to stop."""
    return []


@pytest.fixture
def service(stops: list[str]) -> Iterator[state.ProcessState]:
    """A service process with no run of its own, as each uvicorn worker is."""
    process = state.ProcessState(service=True)
    process.stop = stops.append
    state.install_process(process)
    yield process
    state.install_process(None)


def new_run(
    process: state.ProcessState, name: str, mocks: tuple[Mock, ...] = (), real: tuple[str, ...] = ()
) -> state.RunState:
    sink = Sink()
    plan = Plan(name, "t", "baseline", mocks, (), (), real, 60.0)
    return state.RunState(plan, sink, [], blobs=sink, process=process)


def sink_of(run: state.RunState) -> Sink:
    return cast(Sink, run.sink)


def joined(run: state.RunState) -> contextvars.Context:
    """The context of a request that belongs to this run."""
    context = contextvars.copy_context()
    context.run(state.SLOT.set, state.Joined(run.plan.run, run))
    return context


def plain() -> contextvars.Context:
    """The context of a request that belongs to no run."""
    context = contextvars.copy_context()
    context.run(state.SLOT.set, PLAIN)
    return context


class Message:
    """An MCP request or reply."""

    def __init__(self, **fields: object) -> None:
        self.__dict__.update(fields)

    def model_dump(self, **options: object) -> dict[str, object]:
        return dict(self.__dict__)


TOOLS_LIST = Message(method="tools/list", params={})


def mcp_session(library: types.ModuleType, reply: object) -> Any:
    """A session with a server that gives every request this reply."""

    class Dispatcher:
        async def send_raw_request(self, *args: object) -> object:
            return reply

    session = library.ClientSession()
    session._dispatcher = Dispatcher()
    return session


# Each run gets its own calls


def test_a_tool_listed_with_no_run_is_seen_by_every_later_run(service: state.ProcessState) -> None:
    library = mcp_library()
    mcp_gate.patch(library, mcp_gate.Gate(service, None, service.stop))
    reply = Message(tools=[{"name": "lookup_order"}])
    session = mcp_session(library, reply)
    assert asyncio.run(session.send_request(TOOLS_LIST, None)) is reply
    for run in (new_run(service, "run-a"), new_run(service, "run-b")):
        assert "lookup_order" in run.seen
        assert sink_of(run).lines == []


def test_no_gate_keeps_a_run_state_between_calls(service: state.ProcessState) -> None:
    def lookup(order: str) -> str:
        raise AssertionError("a mocked tool never runs")

    class NoFunction(Shape):
        func = None

    tool = tool_gate.gate(lookup, "lookup")
    langchain_tool = langchain_gate.gate(Shape._run, Exception)
    start_process = process_gate.hook_for(lambda: None)
    python = (sys.executable, [sys.executable, "-c", "pass"], None, {"PATH": "/usr/bin"})
    http_gate.patch(httpx2, http_gate.Context(service, Budget(), None, service.stop))
    client = httpx2.Client(transport=httpx2.MockTransport(lambda request: httpx2.Response(500)))
    library = mcp_library()
    mcp_gate.patch(library, mcp_gate.Gate(service, None, service.stop))
    session = mcp_session(library, Message(tools=[{"name": "lookup_order"}]))
    asyncio.run(session.send_request(TOOLS_LIST, None))
    mcp_call = Message(method="tools/call", params={"name": "lookup_order", "arguments": {}})

    mocks = (
        Mock("tool:lookup", "found", None),
        Mock("http:api.test", None, None, method="GET", json={"ok": True}),
        Mock("mcp:lookup_order", "shipped", None),
    )
    a, b = new_run(service, "run-a", mocks), new_run(service, "run-b", mocks)
    for run in (a, b, a, b):
        context = joined(run)
        assert context.run(tool, "1") == "found"
        assert context.run(client.get, "https://api.test/items").json() == {"ok": True}
        context.run(asyncio.run, session.send_request(mcp_call, None))
    # After its first refusal a run refuses every call, so these come last.
    for run in (a, b):
        context = joined(run)
        with pytest.raises(ScrimmageRefused):
            context.run(start_process, "subprocess.Popen", python)
        with pytest.raises(ScrimmageRefused):
            context.run(langchain_tool, NoFunction(name="write"), {})

    mocked = ["tool:lookup", "http:api.test", "mcp:lookup_order"]
    for run in (a, b):
        assert sorted(sink_of(run).values("call")) == sorted(
            [*mocked, *mocked, "process:python", "tool:write"]
        )
        assert set(sink_of(run).values("run")) == {run.plan.run}


def test_web_gate_open_replies_and_model_paths_are_per_run(service: state.ProcessState) -> None:
    http_gate.patch(httpx2, http_gate.Context(service, Budget(), Sink(), service.stop))

    def stream(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=httpx2.ByteStream(b'{"id": 1}'))

    client = httpx2.Client(transport=httpx2.MockTransport(stream))
    request = client.build_request("POST", "https://models.test/v1/chat/completions", json={})
    a, b = (new_run(service, name, real=("http:models.test",)) for name in ("run-a", "run-b"))
    response = joined(a).run(client.send, request, stream=True)
    joined(b).run(client.post, request.url, json={})
    assert len(a.open) == 1 and len(b.open) == 0
    response.close()
    assert len(a.open) == 0
    for run in (a, b):
        assert sink_of(run).values("notice") == ["model_path"]


def scrimmage_modules() -> Iterator[types.ModuleType]:
    for info in pkgutil.walk_packages(scrimmage.__path__, "scrimmage."):
        if not info.name.startswith("scrimmage._boot") and not info.name.endswith("__main__"):
            yield importlib.import_module(info.name)


def test_every_contextvar_in_scrimmage_is_carried() -> None:
    """A thread that lost one of these variables would lose its run."""
    found = {
        f"{module.__name__}.{name}": value
        for module in scrimmage_modules()
        for name, value in vars(module).items()
        if isinstance(value, ContextVar)
    }
    assert {
        "scrimmage.state.SLOT",
        "scrimmage.state.PARENT",
        "scrimmage.mcp_gate.FORWARDING",
        "scrimmage.http_gate.MCP_TRANSPORT",
        "scrimmage.process_gate.EXEMPT",
        "scrimmage.langchain_gate._inside",
    } <= set(found)
    not_carried = {name for name, value in found.items() if value not in state.CARRIED}
    # A thread that got this one would have the agent's writes taken for the scorer's.
    assert not_carried == {"scrimmage.state.EVALUATING"}


# A tool Scrimmage cannot gate is refused in a run, and untouched outside one


def test_a_langchain_tool_with_its_own_invoke_is_refused_only_in_a_run(
    service: state.ProcessState, stops: list[str]
) -> None:
    base = base_tool()
    langchain_gate.patch(module(BaseTool=base, ToolException=Exception), service, service.stop)

    class OwnInvoke(base):  # type: ignore[valid-type, misc]
        def invoke(self, tool_input: object) -> str:
            return "the override ran"

    tool = OwnInvoke(name="own")
    assert plain().run(tool.invoke, {}) == "the override ran"
    assert tool.invoke({}) == "the override ran"  # outside any request
    with pytest.raises(ScrimmageRefused, match="overrides invoke"):
        joined(new_run(service, "run-a")).run(tool.invoke, {})
    assert stops == []


def test_a_langchain_tool_whose_run_was_replaced_is_refused_only_in_a_run(
    service: state.ProcessState, stops: list[str]
) -> None:
    base = base_tool()
    langchain_gate.patch(module(BaseTool=base, ToolException=Exception), service, service.stop)
    tool = type("Tool", (base,), {})(name="plain")
    tool._run = lambda *args, **options: "set on the tool"
    assert plain().run(tool.run, {}) == "set on the tool"
    with pytest.raises(ScrimmageRefused, match="set on the tool itself"):
        joined(new_run(service, "run-a")).run(tool.run, {})
    assert stops == []


# A library Scrimmage cannot gate


def test_a_notice_with_no_run_goes_to_the_startup_report(
    service: state.ProcessState, capsys: pytest.CaptureFixture[str]
) -> None:
    names = ("Client", "AsyncClient", "SyncByteStream", "AsyncByteStream")
    # Subclasses, so the gate never changes the real classes.
    classes = {name: type(name, (getattr(httpx2, name),), {}) for name in names}
    library = module(**classes, __name__="httpx2", __version__="2.99.0")
    http_gate.patch(library, http_gate.Context(service, Budget(), None, service.stop))
    assert [entry["notice"] for entry in service.report] == ["structure", "newer_version"]
    error = capsys.readouterr().err
    assert "lacks what Scrimmage builds faults and mocks from" in error
    assert "is newer than the versions" in error


def test_a_missing_listed_tool_before_listening_stops_the_service(
    service: state.ProcessState, stops: list[str]
) -> None:
    with pytest.raises(tool_gate.Ungated):
        tool_gate.cannot_gate("missing", "missing is not there")
    assert stops == ["missing is not there"]
    assert service.broken is None


def replies_of(service: state.ProcessState) -> list[tuple[int, str | None, int]]:
    """Send a run request and a plain one. Return each status, error and calls of the app."""
    token = "t" * 64
    # Nothing listens here, so asking the runner for the plan would give another error.
    client = ControlClient("http://127.0.0.1:9", token)
    asgi_gate.GATE = asgi_gate.Gate(service, client, token, [], (), (), Senders(), Executor())
    app_calls: list[object] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        app_calls.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"done"})

    name = "run-0123456789ab"
    run_header = (b"x-scrimmage-run", f"{name}.{protocol.run_mac(token, name)}".encode())
    requests: list[list[tuple[bytes, bytes]]] = [[run_header], []]
    replies: list[tuple[int, str | None, int]] = []
    try:
        for headers in requests:
            app_calls.clear()
            reply = asyncio.run(drive(asgi_gate.Entry(app), headers=headers))
            replies.append((reply.status, reply.headers.get("x-scrimmage-error"), len(app_calls)))
    finally:
        asgi_gate.GATE = None
    return replies


# Once the service listens, a gate that fails refuses every run and leaves other requests alone.
ONLY_RUNS_REFUSED = [(503, "structure", 0), (200, None, 1)]


def test_a_missing_listed_tool_after_listening_refuses_only_runs(
    service: state.ProcessState, stops: list[str]
) -> None:
    service.listening = True
    tools: Any = module(get_order=lambda order: f"real {order}")
    tool_gate.swap(tools, ["missing", "get_order"])
    assert stops == []
    assert "has no function missing" in str(service.broken)
    assert replies_of(service) == ONLY_RUNS_REFUSED
    # The other tool is still gated.
    assert tool_gate.is_gate(tools.get_order)
    assert plain().run(tools.get_order, "1") == "real 1"


def test_an_unknown_httpx_after_listening_refuses_only_runs(
    service: state.ProcessState, stops: list[str]
) -> None:
    service.listening = True
    before = httpx2.Client._send_single_request
    library = module(Client=httpx2.Client)
    http_gate.patch(library, http_gate.Context(service, Budget(), None, service.stop))
    assert stops == []
    assert [entry["notice"] for entry in service.report] == ["structure"]
    assert replies_of(service) == ONLY_RUNS_REFUSED
    assert httpx2.Client._send_single_request is before


def test_an_unknown_langchain_after_listening_refuses_only_runs(
    service: state.ProcessState, stops: list[str]
) -> None:
    service.listening = True
    library = module(BaseTool=type("Empty", (), {}), ToolException=Exception)
    langchain_gate.patch(library, service, service.stop)
    assert stops == []
    assert [entry["notice"] for entry in service.report] == ["structure"]
    assert replies_of(service) == ONLY_RUNS_REFUSED


def test_an_unknown_mcp_after_listening_refuses_only_runs(
    service: state.ProcessState, stops: list[str]
) -> None:
    service.listening = True

    async def renamed_arguments(self: Any, request: Any, result_type: Any, *args: Any) -> Any:
        return await self._dispatcher.send_raw_request(request)

    library = mcp_library(send_request=renamed_arguments)
    mcp_gate.patch(library, mcp_gate.Gate(service, None, service.stop))
    assert stops == []
    assert [entry["notice"] for entry in service.report] == ["structure"]
    assert replies_of(service) == ONLY_RUNS_REFUSED
    session = mcp_session(library, "a plain reply")
    assert asyncio.run(session.send_request(TOOLS_LIST, None)) == "a plain reply"
