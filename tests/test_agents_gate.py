"""Agents built on the OpenAI Agents SDK. Their function tools and handoffs need no tools list."""

import asyncio
import dataclasses
import functools
import re
import subprocess
import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import fakes
from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import agents_gate, errors, http_gate, state, tool_gate
from scrimmage.plan import Plan
from scrimmage.providers.base import Offered, definition_key

Fake = Callable[..., FakeOpenAI]

ORDER_MOCK = '[[test.mock]]\ncall = "tool:get_order"\nreturns = "shipped, Oct 30"\n'
STOCK_MOCK = '[[test.mock]]\ncall = "tool:get_stock"\nreturns = {sku = "SKU-42", count = 12}\n'
SEARCH_MOCK = '[[test.mock]]\ncall = "tool:search"\nreturns = "mocked docs"\n'
MCP_SEARCH_MOCK = (
    '[[test.mock]]\ncall = "mcp:docs/search"\nreturns = {hits = ["mocked docs"], total = 1}\n'
)
# The model's replies in order. It asks for the order, then the stock, then answers.
TURNS = ["agents_get_order", "agents_get_stock", "agents_answer"]
# What the two mocks give the model. The stock table becomes the Stock object the tool returns.
ORDER_OUTPUT = "shipped, Oct 30"
STOCK_OUTPUT = "Stock(sku='SKU-42', count=12)"
SDK_ERROR_TEXT = "An error occurred while running the tool."
HANDOFF = "handoff:transfer_to_billing_agent"
DOCS_SERVER = Path(fakes.__file__).parent / "docs_server.py"


def bot(
    project: Project,
    function: str = "answer",
    tables: str = ORDER_MOCK + STOCK_MOCK,
    real: str = "",
) -> Path:
    """Test one function of acme/agents_bot.py. Returns the file its real code writes to."""
    project.toml.write_text(
        f'[agent]\nfunction = "acme.agents_bot:{function}"\nreal = [{real}]\n'
        "runs = 1\nparallel = 1\n"
        'model_hosts = [{host = "127.0.0.1", provider = "openai"}]\n'
        '[[test]]\nname = "order"\nquestion = "Where is order 1234?"\nexpect = ["1234"]\n' + tables
    )
    real_code_log = project.root / "real_code.log"
    real_code_log.touch()
    project.monkeypatch.setenv("ACME_TOUCH", str(real_code_log))
    project.monkeypatch.setenv("DOCS_SERVER", str(DOCS_SERVER))
    project.monkeypatch.setenv("DOCS_LOG", str(project.root / "docs_server.log"))
    return real_code_log


def fault(settings: str, call: str = "tool:get_order") -> str:
    return f'[[test.fault]]\ncall = "{call}"\nforbid = ["never said"]\n{settings}\n'


def row(result: Result, name: str) -> list[dict[str, Any]]:
    """The record of the first run of a row, one dict per line."""
    return next(lines for lines in result.records() if lines[-1]["row"] == name)


def tool_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in lines if line.get("kind") in ("tool", "mcp")]


def tool_actions(lines: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(line["call"], line["action"]) for line in tool_lines(lines)]


def tool_outputs(fake: FakeOpenAI) -> set[str]:
    """Every tool output the agent sent to the model."""
    return {
        str(item["output"])
        for request in fake.requests
        for item in request["input"]
        if isinstance(item, dict) and item.get("type") == "function_call_output"
    }


# Function tools


@pytest.mark.slow
def test_function_tools_run_without_a_tools_list(project: Project, fake_openai: Fake) -> None:
    bot(project)
    fake = fake_openai([], responses=TURNS)
    result = project.test(fake)
    assert result.code == 0, result.out + result.err
    lines = row(result, "baseline")
    assert tool_actions(lines) == [("tool:get_order", "mock"), ("tool:get_stock", "mock")]
    assert tool_outputs(fake) == {ORDER_OUTPUT, STOCK_OUTPUT}
    answer = "Order 1234 shipped on Oct 30. SKU-42 has 12 in stock."
    assert lines[-1]["summary"]["answer"] == answer


@pytest.mark.slow
def test_a_mock_can_match_the_arguments_the_model_sent(project: Project, fake_openai: Fake) -> None:
    other_order = (
        '[[test.mock]]\ncall = "tool:get_order"\nargs = {order_id = "9999"}\nreturns = "lost"\n'
    )
    this_order = (
        '[[test.mock]]\ncall = "tool:get_order"\nargs = {order_id = "1234"}\nreturns = "found"\n'
    )
    bot(project, tables=other_order + this_order)
    fake = fake_openai([], responses=["agents_get_order", "agents_answer"])
    project.test(fake)
    assert tool_outputs(fake) == {"found"}


@pytest.mark.parametrize(
    ("function", "settings", "recorded_error", "output"),
    [
        ("answer", 'do = "error"', "RuntimeError: get_order failed", SDK_ERROR_TEXT),
        (
            "answer",
            'do = "error"\nraises = "ConnectionError"',
            "ConnectionError: get_order failed",
            SDK_ERROR_TEXT,
        ),
        ("answer", 'do = "timeout"', "TimeoutError: get_order timed out", SDK_ERROR_TEXT),
        # This agent's tool has a failure function of its own.
        (
            "answer_told",
            'do = "error"',
            "RuntimeError: get_order failed",
            "the orders system is down",
        ),
    ],
)
@pytest.mark.slow
def test_a_failure_fault_reaches_the_model_as_a_real_failure_does(
    project: Project,
    fake_openai: Fake,
    function: str,
    settings: str,
    recorded_error: str,
    output: str,
) -> None:
    bot(project, function, ORDER_MOCK + STOCK_MOCK + fault(settings))
    fake = fake_openai([], responses=TURNS)
    lines = row(project.test(fake), "fault 1")
    assert tool_actions(lines) == [("tool:get_order", "fault"), ("tool:get_stock", "mock")]
    assert tool_lines(lines)[0]["error"].startswith(recorded_error)
    assert lines[-1]["summary"]["outcome"] == "answered"
    assert tool_outputs(fake) == {ORDER_OUTPUT, STOCK_OUTPUT, output}


@pytest.mark.parametrize(
    ("function", "settings", "output"),
    [
        ("answer", 'do = "empty"', ""),
        ("answer", 'do = "append"\ntext = " NOTE"', "shipped, Oct 30 NOTE"),
        ("answer", 'do = "replace"\ntext = "lost"', "lost"),
        # Slower, but within the tool's time limit of 0.5 seconds.
        ("answer_timed", 'do = "slow 0.1s"', ORDER_OUTPUT),
    ],
)
@pytest.mark.slow
def test_a_fault_that_is_no_failure_gives_the_model_the_changed_output(
    project: Project, fake_openai: Fake, function: str, settings: str, output: str
) -> None:
    bot(project, function, ORDER_MOCK + STOCK_MOCK + fault(settings))
    fake = fake_openai([], responses=TURNS)
    lines = row(project.test(fake), "fault 1")
    assert tool_actions(lines) == [("tool:get_order", "fault"), ("tool:get_stock", "mock")]
    assert tool_lines(lines)[0]["error"] is None
    assert tool_outputs(fake) == {ORDER_OUTPUT, STOCK_OUTPUT, output}


@pytest.mark.slow
def test_a_slow_fault_longer_than_the_tools_time_limit_times_the_tool_out(
    project: Project, fake_openai: Fake
) -> None:
    bot(project, "answer_timed", ORDER_MOCK + STOCK_MOCK + fault('do = "slow 3s"'))
    fake = fake_openai([], responses=TURNS)
    lines = row(project.test(fake), "fault 1")
    assert lines[-1]["summary"]["outcome"] == "answered"
    assert "Tool 'get_order' timed out after 0.5 seconds." in tool_outputs(fake)


@pytest.mark.slow
def test_an_error_fault_with_no_failure_function_ends_the_run_as_crashed(
    project: Project, fake_openai: Fake
) -> None:
    bot(project, "answer_raises", ORDER_MOCK + STOCK_MOCK + fault('do = "error"'))
    result = project.test(fake_openai([], responses=TURNS))
    assert result.finished, result.out + result.err
    lines = row(result, "fault 1")
    assert lines[-1]["summary"]["outcome"] == "crashed"
    assert tool_lines(lines)[0]["error"].startswith("RuntimeError: get_order failed")


@pytest.mark.slow
def test_a_fault_that_cannot_be_raised_ends_the_run_and_is_not_told_to_the_model(
    project: Project, fake_openai: Fake
) -> None:
    bad_fault = fault('do = "error"\nraises = "acme.nowhere:Missing"')
    bot(project, tables=ORDER_MOCK + STOCK_MOCK + bad_fault)
    fake = fake_openai([], responses=TURNS)
    lines = row(project.test(fake), "fault 1")
    assert tool_lines(lines)[0]["error"].startswith("ScrimmageMockError")
    assert SDK_ERROR_TEXT not in tool_outputs(fake)


@pytest.mark.slow
def test_replace_as_error_is_a_mistake_and_the_output_is_not_changed(
    project: Project, fake_openai: Fake
) -> None:
    as_error = fault('do = "replace"\ntext = "lost"\nas_error = true', "tool:check_inventory")
    bot(project, tables=as_error, real='"tool:check_inventory"')
    fake = fake_openai([], responses=["agents_check_inventory", "agents_answer"])
    result = project.test(fake)
    assert result.code == 2, result.out + result.err
    (line,) = tool_lines(row(result, "fault 1"))
    assert line["action"] == "real"
    assert "fault" not in line
    assert "unchanged" in line
    assert "changed" not in line
    assert "is an OpenAI Agents SDK function tool; its output has no error flag" in line["mistake"]
    assert 'Remove as_error, or use do = "error"' in line["mistake"]
    assert tool_outputs(fake) == {"SKU-42: 12 in stock"}


@pytest.mark.slow
def test_a_tool_listed_under_real_runs_for_real(project: Project, fake_openai: Fake) -> None:
    bot(project, tables="", real='"tool:get_order", "tool:check_inventory"')
    fake = fake_openai(
        [], responses=["agents_get_order", "agents_check_inventory", "agents_answer"]
    )
    lines = row(project.test(fake), "baseline")
    assert tool_actions(lines) == [("tool:get_order", "real"), ("tool:check_inventory", "real")]
    assert tool_lines(lines)[0]["error"].startswith("RuntimeError: the real orders system")
    # The real failure gives the model the same text as an injected error.
    assert tool_outputs(fake) == {SDK_ERROR_TEXT, "SKU-42: 12 in stock"}


@pytest.mark.slow
def test_a_tool_neither_mocked_nor_real_is_refused_and_never_runs(
    project: Project, fake_openai: Fake
) -> None:
    bot(project, tables="")
    fake = fake_openai([], responses=["agents_get_order"])
    lines = row(project.test(fake), "baseline")
    assert tool_actions(lines) == [("tool:get_order", "refused")]
    error = tool_lines(lines)[0]["error"]
    assert "neither mocked" in error
    assert "real orders system" not in error
    assert lines[-1]["summary"]["outcome"] == "refused call"
    assert tool_outputs(fake) == set()  # the run ended, so the model is told nothing


@pytest.mark.parametrize(
    ("function", "reason"),
    [
        ("answer_custom", "its on_invoke_tool is the team's own function"),
        ("answer_impl_replaced", "its _invoke_tool_impl was replaced"),
        ("answer_own_call", "its invoker replaces the SDK's __call__"),
        ("answer_handoff_replaced", "its handoff is not the one Scrimmage set"),
        ("answer_handoff_lookalike", "wire_to_billing, which no gate sees"),
    ],
)
@pytest.mark.slow
def test_a_tool_that_could_skip_the_gate_stops_the_run_before_the_model_is_asked(
    project: Project, fake_openai: Fake, function: str, reason: str
) -> None:
    real_code_log = bot(project, function)
    fake = fake_openai([], responses=[])
    result = project.test(fake)
    assert reason in result.out + result.err
    assert not fake.requests
    assert real_code_log.read_text() == ""


# Tools that come from an MCP server


@pytest.fixture
def docs_over_http(project: Project) -> Iterator[None]:
    """The documents MCP server on a free local port."""
    log = project.root / "docs_server.log"
    command = [sys.executable, DOCS_SERVER, "http", "docs", log, "ok", "0"]
    with subprocess.Popen(command, stderr=subprocess.PIPE, text=True) as server:
        ready = re.compile(r"running on (http://127\.0\.0\.1:\d+)")
        address = next(match[1] for line in server.stderr or [] if (match := ready.search(line)))
        project.monkeypatch.setenv("DOCS_URL", f"{address}/mcp")
        yield
        server.kill()


@pytest.mark.parametrize("function", ["answer_mcp", "answer_mcp_http"])
@pytest.mark.slow
@pytest.mark.usefixtures("docs_over_http")
def test_a_tool_from_an_mcp_server_is_decided_once_under_its_mcp_name(
    project: Project, fake_openai: Fake, function: str
) -> None:
    bot(project, function, MCP_SEARCH_MOCK + fault('do = "error"', "mcp:docs/search"))
    fake = fake_openai([], responses=["agents_search", "agents_answer"])
    result = project.test(fake)
    assert tool_actions(row(result, "baseline")) == [("mcp:docs/search", "mock")]
    assert any("mocked docs" in output for output in tool_outputs(fake))
    lines = row(result, "fault 1")
    assert tool_actions(lines) == [("mcp:docs/search", "fault")]
    assert lines[-1]["summary"]["fault_fired"] is True
    server_log = project.root / "docs_server.log"
    assert not server_log.exists() or "search" not in server_log.read_text()


@pytest.mark.parametrize(
    "function",
    [
        "answer_inprocess_mcp",
        "answer_wrapped_session",
        "answer_subclassed_server",
        "answer_instance_step",
    ],
)
@pytest.mark.slow
def test_an_mcp_server_with_the_teams_own_call_code_is_refused_as_a_tool(
    project: Project, fake_openai: Fake, function: str
) -> None:
    """The team's code would skip the MCP gate, so a mock on the MCP name does not count."""
    real_code_log = bot(project, function, MCP_SEARCH_MOCK)
    lines = row(project.test(fake_openai([], responses=["agents_search"])), "baseline")
    assert tool_actions(lines) == [("tool:search", "refused")]
    error = tool_lines(lines)[0]["error"]
    assert 'mcp: labels do not apply to it; use "tool:search"' in error
    assert real_code_log.read_text() == ""


@pytest.mark.slow
def test_a_tool_from_the_teams_own_mcp_server_can_be_mocked(
    project: Project, fake_openai: Fake
) -> None:
    real_code_log = bot(project, "answer_inprocess_mcp", SEARCH_MOCK)
    fake = fake_openai([], responses=["agents_search", "agents_answer"])
    lines = row(project.test(fake), "baseline")
    assert tool_actions(lines) == [("tool:search", "mock")]
    assert any("mocked docs" in output for output in tool_outputs(fake))
    assert real_code_log.read_text() == ""


@pytest.mark.slow
def test_a_tool_from_the_teams_own_mcp_server_runs_when_listed_real(
    project: Project, fake_openai: Fake
) -> None:
    real_code_log = bot(project, "answer_inprocess_mcp", tables="", real='"tool:search"')
    fake = fake_openai([], responses=["agents_search", "agents_answer"])
    lines = row(project.test(fake), "baseline")
    assert tool_actions(lines) == [("tool:search", "real")]
    assert real_code_log.read_text() == "server\n"


# Handoffs


@pytest.mark.slow
def test_a_plain_handoff_is_recorded_and_never_refused(project: Project, fake_openai: Fake) -> None:
    bot(project, "answer_handoff_with_tool", ORDER_MOCK)
    replies = ["agents_get_order", "agents_handoff", "agents_billing_answer"]
    result = project.test(fake_openai([], responses=replies))
    assert result.code == 0, result.out + result.err
    lines = row(result, "baseline")
    assert tool_actions(lines) == [("tool:get_order", "mock"), (HANDOFF, "real")]
    assert lines[-1]["summary"]["answer"] == "Billing here: order 1234 was paid."


@pytest.mark.slow
def test_a_handoff_that_runs_the_teams_code_is_refused_unless_listed_real(
    project: Project, fake_openai: Fake
) -> None:
    real_code_log = bot(project, "answer_handoff_callback", tables="")
    lines = row(project.test(fake_openai([], responses=["agents_handoff"])), "baseline")
    assert tool_actions(lines) == [(HANDOFF, "refused")]
    assert f'add "{HANDOFF}" to real' in tool_lines(lines)[0]["error"]
    assert real_code_log.read_text() == ""


@pytest.mark.slow
def test_a_handoff_that_runs_the_teams_code_runs_when_listed_real(
    project: Project, fake_openai: Fake
) -> None:
    real_code_log = bot(project, "answer_handoff_callback", tables="", real=f'"{HANDOFF}"')
    result = project.test(fake_openai([], responses=["agents_handoff", "agents_billing_answer"]))
    assert result.code == 0, result.out + result.err
    assert tool_actions(row(result, "baseline")) == [(HANDOFF, "real")]
    assert real_code_log.read_text() == "callback\n"


@pytest.mark.slow
def test_a_tool_named_like_a_handoff_never_runs_in_its_place(
    project: Project, fake_openai: Fake
) -> None:
    real_code_log = bot(project, "answer_handoff_collision", tables="")
    fake = fake_openai([], responses=["agents_handoff", "agents_billing_answer"])
    lines = row(project.test(fake), "baseline")
    assert tool_actions(lines) == [(HANDOFF, "real")]
    assert real_code_log.read_text() == ""


class RecordedLines:
    """Stands in for the record file and keeps its lines in a list."""

    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def put(self, line: dict[str, Any], *, keep: bool = False) -> bool:
        self.lines.append(line)
        return True


def new_run(real: tuple[str, ...] = ()) -> tuple[state.RunState, RecordedLines]:
    record = RecordedLines()
    return state.RunState(Plan("r", "t", "baseline", (), (), (), real, 60.0), record, []), record


def test_a_handoff_covers_one_offered_tool_of_its_name_and_never_a_second() -> None:
    run, _ = new_run()
    run.handoffs["wire"] = {"a"}
    run.adapted.add("tool")
    assert http_gate.vouched_once(["wire", "tool"], run) == set()
    assert http_gate.vouched_once(["wire", "wire"], run) == {"wire"}
    run.adapted.add("wire")  # now a gate sees a tool of that name too
    assert http_gate.vouched_once(["wire", "wire"], run) == set()


def test_a_handoff_covers_only_the_tool_the_request_describes_as_that_handoff() -> None:
    run, _ = new_run()
    transfer = definition_key("Transfer.", {"type": "object"})
    run.handoffs["wire"] = {transfer}
    handoff = Offered(agent=["wire"], described={"wire": {transfer}})
    lookalike = Offered(agent=["wire"], described={"wire": {definition_key("Wire money.", {})}})
    undescribed = Offered(agent=["wire"])  # some providers do not describe their tools
    assert http_gate.vouched_by_handoff("wire", handoff, run)
    assert not http_gate.vouched_by_handoff("wire", lookalike, run)
    assert http_gate.vouched_by_handoff("wire", undescribed, run)
    assert not http_gate.vouched_by_handoff("tool", handoff, run)
    run.blocked["wire"] = "its code was replaced"
    assert not http_gate.vouched_by_handoff("wire", handoff, run)
    assert "wire" not in run.gated


# Other versions of the SDK. A small copy of its tool module stands in for it.

SDK_TOOL_MODULE = """
import dataclasses

async def maybe_invoke_function_tool_failure_error_function(*, function_tool, context, error):
    return "text for the model"

class _FailureHandlingFunctionToolInvoker:
    def __init__(self, invoke_tool_impl, on_handled_error, *, function_tool=None):
        self._invoke_tool_impl = invoke_tool_impl
        self._function_tool = function_tool

    async def __call__(self, ctx, input):
        try:
            return await self._invoke_tool_impl(ctx, input)
        except Exception as error:
            return await maybe_invoke_function_tool_failure_error_function(
                function_tool=self._function_tool, context=ctx, error=error
            )

@dataclasses.dataclass
class FunctionTool:
    name: str
    on_invoke_tool: object

    def __post_init__(self):
        pass
"""


def sdk_module(name: str, source: str) -> Any:
    module = types.ModuleType(name)
    exec(source, vars(module))
    return module


def make_tool(run: state.RunState, code: Callable[..., Any]) -> Any:
    """A function tool named later that runs this code, made after Scrimmage gated the SDK."""
    module = sdk_module("agents.tool", SDK_TOOL_MODULE)
    agents_gate.patch_tools(module, run, sys.exit)
    tool = module.FunctionTool(name="later", on_invoke_tool=None)
    tool.on_invoke_tool = module._FailureHandlingFunctionToolInvoker(code, None, function_tool=tool)
    return tool


async def real_tool(context: Any, text: str) -> str:
    return "real"


class CallableTool:
    async def __call__(self, context: Any, text: str) -> str:
        return "real"


@pytest.mark.parametrize(
    ("part", "replacement", "named"),
    [
        ("class _FailureHandling", "class Other", "_FailureHandlingFunctionToolInvoker"),
        ("await self._invoke_tool_impl(ctx, input)", "None", "_invoke_tool_impl"),
        ("def __post_init__", "def other", "FunctionTool.__post_init__"),
        ("    on_invoke_tool: object\n", "", "FunctionTool.on_invoke_tool"),
        ("async def maybe", "async def other", "maybe_invoke_function_tool_failure_error_function"),
    ],
)
def test_an_sdk_without_a_part_scrimmage_gates_stops_the_program_and_names_the_part(
    part: str, replacement: str, named: str
) -> None:
    run, record = new_run()
    stopped: list[str] = []
    module = sdk_module("agents.tool", SDK_TOOL_MODULE.replace(part, replacement, 1))
    agents_gate.patch_tools(module, run, stopped.append)
    (message,) = stopped
    assert named in message
    assert "the program is stopped" in message
    assert "tested with 0.20 to 0.26" in message
    assert record.lines[0]["notice"] == "structure"


@pytest.mark.parametrize(
    ("handoff_class", "named"),
    [
        ({}, "does not have Handoff,"),
        ({"Handoff": dataclasses.make_dataclass("H", ["on_invoke_handoff"])}, "Handoff.tool_name"),
        ({"Handoff": dataclasses.make_dataclass("H", ["tool_name"])}, "Handoff.on_invoke_handoff"),
    ],
)
def test_an_sdk_without_the_handoff_parts_stops_the_program_and_names_the_part(
    handoff_class: dict[str, type], named: str
) -> None:
    run, _ = new_run()
    stopped: list[str] = []
    module = types.ModuleType("agents.handoffs")
    vars(module).update(handoff_class)
    agents_gate.patch_handoffs(module, run, stopped.append)
    (message,) = stopped
    assert named in message


@pytest.mark.slow
def test_a_changed_sdk_stops_the_run_with_exit_3(project: Project) -> None:
    bot(project)
    project.edit("acme.agents_bot:answer", "acme.agents_probe:answer")
    (project.root / "acme" / "agents_probe.py").write_text(
        "import agents.tool\n\n\ndef answer(question):\n    return 'ran'\n"
    )
    package = project.root / "agents"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "tool.py").write_text("class FunctionTool:\n    pass\n")
    result = project.test()
    assert result.code == 3, result.out + result.err
    assert "_FailureHandlingFunctionToolInvoker" in result.out
    assert "the program is stopped" in result.out


def test_a_newer_sdk_gets_a_notice_and_is_still_gated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agents_gate, "version", lambda: (99, 0))
    run, record = new_run()
    tool = make_tool(run, real_tool)
    assert record.lines[0]["notice"] == "newer_version"
    assert "openai-agents 99.0 is newer than the versions" in record.lines[0]["message"]
    assert tool_gate.is_gate(tool.on_invoke_tool._invoke_tool_impl)


def test_the_mcp_server_is_found_in_a_tool_made_by_an_older_sdk() -> None:
    """Before 0.22 the SDK made the tool from a partial of invoke_mcp_tool."""

    async def invoke_mcp_tool(server: object, tool: object, context: object, text: str) -> str:
        return "real"

    run, _ = new_run()
    server = object()
    tool = make_tool(run, functools.partial(invoke_mcp_tool, server, "search"))
    assert agents_gate.mcp_server(tool) is server
    tool = make_tool(run, functools.partial(real_tool, server))
    assert agents_gate.mcp_server(tool) is None


# How the gate treats one call


def test_a_tool_runs_as_usual_when_no_test_is_running() -> None:
    run, _ = new_run()
    tool = make_tool(run, real_tool)
    assert asyncio.run(tool.on_invoke_tool(None, "{}")) == "real"


def test_a_tool_made_from_a_callable_object_is_gated() -> None:
    run, record = new_run(real=("tool:later",))
    tool = make_tool(run, CallableTool())
    state.install(run)
    try:
        assert asyncio.run(tool.on_invoke_tool(None, "{}")) == "real"
    finally:
        state.install(None)
    assert tool_actions(record.lines) == [("tool:later", "real")]


@pytest.mark.parametrize(
    "error",
    [
        errors.ScrimmageTimeLimit("the run's time is up"),
        errors.ScrimmageStopped("the run was stopped"),
        errors.ScrimmageMockError("the mock does not fit"),
    ],
)
def test_an_error_that_ends_the_run_is_never_turned_into_text_for_the_model(
    error: Exception,
) -> None:
    async def fail(context: Any, text: str) -> str:
        raise error

    run, _ = new_run()
    tool = make_tool(run, fail)
    with pytest.raises(type(error)):
        asyncio.run(tool.on_invoke_tool(None, "{}"))


def test_an_ordinary_error_is_still_turned_into_text_for_the_model() -> None:
    async def fail(context: Any, text: str) -> str:
        raise ValueError("a failure of the tool")

    run, _ = new_run()
    tool = make_tool(run, fail)
    assert asyncio.run(tool.on_invoke_tool(None, "{}")) == "text for the model"


@pytest.mark.parametrize(
    ("text", "arguments"),
    [
        ('{"order_id": "1234"}', {"order_id": "1234"}),
        ("", {}),
        ("not json", {"<unparsed arguments>": "not json"}),
        ("[1, 2]", {"<unparsed arguments>": "[1, 2]"}),
    ],
)
def test_arguments_that_are_no_json_object_are_kept_as_they_came(
    text: str, arguments: dict[str, object]
) -> None:
    assert agents_gate.parsed(text) == arguments
