"""Agents built on LangChain and LangGraph, whose tools Scrimmage finds without a tools list."""

import asyncio
import functools
import importlib.util
import json
import linecache
import sys
import threading
import time
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from conftest import ACME, EXAMPLE_FAULT, Project, Result, TimeLimit
from fakes.openai_server import FakeOpenAI
from scrimmage import langchain_gate, mocks, state, tool_gate
from scrimmage.config import Fault
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from scrimmage.start import BadAnswerPath, pick

Fake = Callable[[list[str]], FakeOpenAI]
TOOLS_LINE = (
    'tools    = ["acme.tools:get_order", "acme.tools:check_inventory", '
    '"acme.tools:refund_order", "acme.tools:get_stock"]\n'
)
ANSWER_LINE = 'answer   = "messages[-1].content"\n'
REAL_LINE = 'real     = ["tool:check_inventory"]'
ORDER_MOCK_CALL = 'call    = "tool:get_order"'
STOCK_MOCK = (
    '[[test.mock]]\ncall    = "tool:get_stock"             # returns an acme.models.Stock object\n'
    'returns = {sku = "SKU-42", count = 12}\n'
)
FULL_ANSWER = "Order 1234 shipped on Oct 30. SKU-42 has 12 in stock."
MISSPELLED_FAULT = EXAMPLE_FAULT.replace("tool:get_order", "tool:get_ordr")
# On Python 3.14 a bad annotation raises when it is read, not when the function is defined.
LAZY_ANNOTATIONS = pytest.mark.needs_python(min=(3, 14), reason="before 3.14 the annotation raises")


def graph(
    project: Project, function: str = "answer", fault: str = EXAMPLE_FAULT, runs: int = 1
) -> None:
    """Use an agent from acme/graph.py, with no tools list."""
    project.edit(TOOLS_LINE, "")
    project.edit(
        'function = "acme.agent:answer"',
        f'function = "acme.graph:{function}"\n{ANSWER_LINE}runs     = {runs}\nparallel = 1',
    )
    project.edit(EXAMPLE_FAULT, fault)


def without_model(project: Project, function: str, fault: str = "", runs: int = 1) -> None:
    """Use an agent that calls its tools itself, asks no model and returns text."""
    graph(project, function, fault, runs)
    project.edit(ANSWER_LINE, "")
    project.edit("[agent]\n", '[agent]\nmax_cost_usd = "none"\n')


def report_tool(project: Project, returns: str, fault: str = "") -> None:
    """Use a tool that returns a content and an artifact, with this mock."""
    project.edit('returns = "shipped, Oct 30"', f"returns = {returns}")
    project.edit(ORDER_MOCK_CALL, 'call    = "tool:get_report"')
    project.edit(STOCK_MOCK, "")
    without_model(project, "report_tool", fault)


def fault_on(tool: str, do: str, extra: str = "") -> str:
    return f'[[test.fault]]\ncall = "tool:{tool}"\ndo = "{do}"\nforbid = ["never said"]\n{extra}'


def run_test(project: Project, replies: list[str] = ACME) -> tuple[Result, FakeOpenAI]:
    """Run against a fake model that may be left with unused replies."""
    fake = FakeOpenAI(replies)
    fake.start()
    try:
        return project.test(fake), fake
    finally:
        fake.stop()


def run_unsafe(
    project: Project, function: str, module: str = "acme.unsafe"
) -> tuple[Result, FakeOpenAI]:
    """Run an agent whose tool tries to skip the gate."""
    graph(project, function, "")
    project.edit(f"acme.graph:{function}", f"{module}:{function}")
    return run_test(project)


def wrote(result: Result) -> bool:
    """Whether the real code of a tool in acme/unsafe.py ran."""
    return (result.root / "wrote").exists()


def row(result: Result, name: str) -> list[dict[str, object]]:
    return next(lines for lines in result.records() if lines[-1]["row"] == name)


def tool_lines(lines: list[dict[str, object]]) -> list[dict[str, object]]:
    return [x for x in lines if x.get("kind") == "tool"]


def summary(lines: list[dict[str, object]]) -> dict[str, Any]:
    return cast(dict[str, Any], lines[-1]["summary"])


def recorded_args(line: dict[str, object]) -> str:
    return cast(dict[str, str], line["args"])["preview"]


def tool_messages(fake: FakeOpenAI) -> set[str]:
    """What the model was told its tools returned."""
    return {
        str(message["content"])
        for request in fake.requests
        for message in request["messages"]
        if message.get("role") == "tool"
    }


@pytest.mark.parametrize("function", ["answer", "answer_async"])
@pytest.mark.slow
def test_the_same_file_without_a_tools_list_runs_the_same_rows(
    project: Project, fake_openai: Fake, function: str
) -> None:
    graph(project, function)
    fake = fake_openai(ACME)
    result = project.test(fake)
    assert len(result.records()) == 2
    baseline = row(result, "baseline")
    assert [(x["call"], x["action"]) for x in tool_lines(baseline)] == [
        ("tool:get_order", "mock"),
        ("tool:get_stock", "mock"),
    ]
    assert summary(baseline)["answer"] == FULL_ANSWER
    # The mock table became the type that get_stock returns.
    assert any("Stock(" in text for text in tool_messages(fake))
    fault = row(result, "fault 1")
    assert tool_lines(fault)[0]["action"] == "fault"
    assert summary(fault)["fault_fired"] is True


@pytest.mark.parametrize(
    ("function", "tool"),
    [
        pytest.param("renamed", "lookup_order", id="name_the_model_sees"),
        pytest.param("plain_tool", "get_order", id="plain_tool_class"),
        pytest.param("async_tool", "get_order_async", id="async_tool"),
    ],
)
@pytest.mark.slow
def test_each_kind_of_tool_can_be_mocked(project: Project, function: str, tool: str) -> None:
    project.edit(ORDER_MOCK_CALL, f'call    = "tool:{tool}"')
    without_model(project, function)
    result = project.test()
    assert result.summaries()[0]["answer"] == "shipped, Oct 30"


@pytest.mark.slow
def test_a_tool_class_with_ordinary_overrides_is_mocked(project: Project) -> None:
    result, _ = run_unsafe(project, "ordinary_tool")
    assert result.code == 0, result.out + result.err
    assert [x["action"] for x in tool_lines(result.records()[0])] == ["mock", "mock"]


@pytest.mark.slow
def test_a_framework_tool_can_also_be_listed_under_tools(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, fault="")
    project.edit("[agent]\n", '[agent]\ntools = ["acme.graph:get_order", "acme.graph:get_stock"]\n')
    project.edit(REAL_LINE, "real = []")
    result = project.test(fake_openai(ACME))
    assert result.code == 0, result.out + result.err
    assert [x["action"] for x in tool_lines(result.records()[0])] == ["mock", "mock"]


@pytest.mark.slow
def test_three_parallel_tool_calls_get_three_distinct_numbers(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, "answer_handled", fault_on("get_order", "error"))
    result = project.test(fake_openai(["acme_three_orders", "acme_answer"]))
    faults = [cast(dict[str, int], x["fault"]) for x in tool_lines(row(result, "fault 1"))]
    assert sorted(fault["n"] for fault in faults) == [1, 2, 3]


@pytest.mark.parametrize(
    ("real_function", "injected_function", "outcome"),
    [
        ("real_failure", "answer", "crashed"),
        ("real_failure_handled", "answer_handled", "answered"),
    ],
)
@pytest.mark.slow
def test_a_real_toolexception_and_an_injected_error_are_handled_alike(
    project: Project, real_function: str, injected_function: str, outcome: str
) -> None:
    graph(project, injected_function, fault_on("get_order", "error"))
    result, injected_model = run_test(project)
    injected = row(result, "fault 1")

    # The same bot, with a get_order whose own code raises ToolException.
    project.edit(f"acme.graph:{injected_function}", f"acme.graph:{real_function}")
    project.edit(fault_on("get_order", "error"), "")
    project.edit(f'[[test.mock]]\n{ORDER_MOCK_CALL}\nreturns = "shipped, Oct 30"\n', "")
    project.edit(REAL_LINE, 'real = ["tool:get_order"]')
    result, real_model = run_test(project)
    real = result.records()[-1]

    assert tool_lines(injected)[0]["action"] == "fault"
    assert tool_lines(real)[0]["action"] == "real"
    for lines in (injected, real):
        assert tool_lines(lines)[0]["error"] == "ToolException: get_order failed"
        assert summary(lines)["outcome"] == outcome
    # The same failure message reached the model, or none did.
    assert {text for text in tool_messages(real_model) if "failed" in text} == {
        text for text in tool_messages(injected_model) if "failed" in text
    }


@pytest.mark.slow
def test_an_async_agent_can_turn_an_injected_error_into_text(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, "answer_handled_async", fault_on("get_order", "error"))
    fake = fake_openai(ACME)
    result = project.test(fake)
    assert summary(row(result, "fault 1"))["outcome"] == "answered"
    assert "get_order failed" in tool_messages(fake)


@pytest.mark.slow
def test_an_empty_fault_reaches_the_model_as_an_empty_tool_message(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, fault=fault_on("get_order", "empty"))
    fake = fake_openai(ACME)
    result = project.test(fake)
    assert result.finished, result.out + result.err
    fault = row(result, "fault 1")
    line = tool_lines(fault)[0]
    assert (line["call"], line["action"], line["error"]) == ("tool:get_order", "fault", None)
    assert cast(dict[str, str], line["result"])["preview"] == ""
    assert summary(fault)["fault_fired"] is True
    assert "" in tool_messages(fake)


@pytest.mark.slow
def test_a_slow_fault_delays_a_tool_and_the_agent_still_answers(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, fault=fault_on("get_order", "slow 0.3s"))
    result = project.test(fake_openai(ACME))
    fault = row(result, "fault 1")
    line = tool_lines(fault)[0]
    assert (line["action"], line["under"]) == ("fault", "mock")
    assert cast(int, line["slowed_ms"]) >= 250 and "cut_by" not in line
    assert summary(fault)["fault_fired"] is True
    assert summary(fault)["answer"] == FULL_ANSWER


@pytest.mark.slow
def test_a_mock_with_no_artifact_is_a_mistake_for_a_tool_that_returns_one(
    project: Project,
) -> None:
    report_tool(project, '["only the report"]')
    result = project.test()
    assert result.code == 2, result.out + result.err
    assert "must be a list of two items: its content and its artifact" in " ".join(
        result.out.split()
    )
    assert result.summaries()[0]["answer"] is None


@pytest.mark.slow
def test_append_on_a_content_and_artifact_tool_changes_the_content_only(project: Project) -> None:
    fault = fault_on("get_report", "append", 'text = "!!"\n')
    report_tool(project, '["the report", {a = "b"}]', fault)
    result = project.test()
    # The answer never says "shipped", so the baseline fails its expect.
    assert result.code == 1, result.out + result.err
    assert summary(row(result, "baseline"))["answer"] == "the report"
    assert summary(row(result, "fault 1"))["answer"] == "the report!!"
    line = tool_lines(row(result, "fault 1"))[0]
    assert (line["action"], line["under"], line["mock"]) == ("fault", "mock", 0)
    assert cast(dict[str, str], line["result"])["preview"].startswith('["the report"')
    assert cast(dict[str, object], line["changed"])["parts"] == ["result"]

    content, put_back = langchain_gate.artifact_content(("the report", {"a": "b"}))
    assert content == "the report"
    assert put_back("new") == ("new", {"a": "b"})


@pytest.mark.slow
def test_empty_on_a_content_and_artifact_tool_is_a_mistake(project: Project) -> None:
    report_tool(project, '["the report", {a = "b"}]', fault_on("get_report", "empty"))
    result = project.test()
    assert result.code == 2, result.out + result.err
    fault = row(result, "fault 1")
    line = tool_lines(fault)[0]
    assert line["action"] != "fault" and "fault" not in line
    assert summary(fault)["fault_fired"] is False
    fix = 'mock it with an empty pair, such as returns = ["", {}]'
    assert fix in str(line["mistake"]) and fix in result.out + result.err


@pytest.mark.slow
def test_a_real_error_in_an_async_tool_is_recorded(project: Project) -> None:
    without_model(project, "async_tool")
    project.edit(REAL_LINE, 'real = ["tool:*"]')
    (lines,) = project.test().records()
    assert str(tool_lines(lines)[0]["error"]).startswith("RuntimeError: the real orders")


@pytest.mark.slow
def test_a_sync_tool_called_through_arun_is_one_call(project: Project) -> None:
    without_model(project, "sync_tool_through_arun")
    (lines,) = project.test().records()
    assert [x["call"] for x in tool_lines(lines)] == ["tool:check_inventory"]
    assert summary(lines)["answer"] == "SKU-42: 12 in stock"


@pytest.mark.slow
def test_a_tool_called_from_inside_a_tool_is_a_call_of_its_own(project: Project) -> None:
    without_model(project, "nested")
    project.edit(REAL_LINE, 'real = ["tool:*"]')
    (lines,) = project.test().records()
    # The inner call ends first, so it is written first.
    assert [x["call"] for x in tool_lines(lines)] == ["tool:check_inventory", "tool:outer"]


# Tools that must not run


@pytest.mark.slow
def test_an_unlisted_write_tool_is_refused_and_never_runs(project: Project) -> None:
    graph(project, fault="")
    result, _ = run_test(project, ["acme_refund_order", "acme_answer"])
    assert result.code == 2
    assert {s["outcome"] for s in result.summaries()} == {"refused call"}
    (line,) = tool_lines(result.records()[0])
    assert (line["call"], line["action"]) == ("tool:refund_order", "refused")
    assert "must never run" not in result.out


@pytest.mark.slow
def test_a_run_function_from_a_mixin_is_gated(project: Project) -> None:
    without_model(project, "mixin_tool")
    result = project.test()
    assert result.code == 2, result.out + result.err
    assert {s["outcome"] for s in result.summaries()} == {"refused call"}
    assert "REAL WRITE RAN" not in str(result.summaries()[0]["answer"])


@pytest.mark.parametrize(
    ("function", "reason"),
    [
        # Another tool of the same name is gated, and does not vouch for this one.
        ("same_name_as_a_gated_tool", "its class overrides invoke"),
        ("run_set_on_the_class_later", "its class overrides run"),
        ("run_set_on_the_tool", "_run is set on the tool itself"),
    ],
)
@pytest.mark.slow
def test_a_tool_that_skips_the_gate_stops_the_test_before_the_model_is_asked(
    project: Project, function: str, reason: str
) -> None:
    result, fake = run_unsafe(project, function)
    assert result.code == 2, result.out + result.err
    assert not wrote(result) and fake.requests == []
    assert f"get_order cannot be gated, because {reason}" in result.out


@pytest.mark.parametrize(
    ("function", "reason"),
    [
        ("run_set_on_the_tool_called_directly", "_run is set on the tool itself"),
        ("override_with_no_init", "its class overrides invoke"),
        # These two have a second problem beside the override.
        ("static_run_and_override", "its class overrides invoke"),
        ("post_init_run_and_override", "its class overrides invoke"),
    ],
)
@pytest.mark.slow
def test_a_tool_that_skips_the_gate_is_refused_when_the_agent_calls_it(
    project: Project, function: str, reason: str
) -> None:
    result, _ = run_unsafe(project, function)
    assert result.code == 2, result.out + result.err
    assert not wrote(result)
    assert f"get_order cannot be gated, because {reason}" in result.out


@pytest.mark.parametrize("name", ["__call__", "invoke", "run", "abatch", "_parse_input"])
@pytest.mark.slow
def test_an_override_of_any_library_function_is_refused(project: Project, name: str) -> None:
    project.monkeypatch.setenv("OVERRIDE", name)
    result, _ = run_unsafe(project, "override_named_by_the_test")
    assert result.code == 2, result.out + result.err
    assert not wrote(result)
    assert (
        f"get_order cannot be gated, because its class overrides {name}; "
        "move the work into _run or _arun"
    ) in result.out


@pytest.mark.parametrize(
    ("function", "tool"), [("answer", "write_order"), ("answer_other", "other_tool")]
)
@pytest.mark.slow
def test_listing_a_tool_does_not_vouch_for_one_that_skips_the_gate(
    project: Project, function: str, tool: str
) -> None:
    project.edit("[agent]\n", f'[agent]\ntools = ["acme.listed:{tool}", "acme.listed:get_stock"]\n')
    project.edit(REAL_LINE, "real = []")
    project.edit(ORDER_MOCK_CALL, f'call    = "tool:{tool}"')
    result, fake = run_unsafe(project, function, "acme.listed")
    assert result.code == 2, result.out + result.err
    assert not wrote(result) and fake.requests == []
    assert f"offered {tool}, which no gate sees" in result.out


@pytest.mark.slow
def test_a_tool_that_no_gate_sees_stops_the_test_beside_tools_that_are_gated(
    project: Project,
) -> None:
    graph(project, "answer_unseen", "")
    result, fake = run_test(project)
    assert result.code == 2 and fake.requests == []
    assert "offered delete_all, which no gate sees" in result.out


@pytest.mark.slow
def test_a_wrapper_copying_a_gates_attributes_is_gated_itself(project: Project) -> None:
    result, _ = run_unsafe(project, "wrapped_gate")
    assert result.code == 0, result.out + result.err
    assert not wrote(result)
    assert [x["action"] for x in tool_lines(result.records()[0])] == ["mock", "mock"]


@pytest.mark.slow
def test_a_renamed_copy_of_a_safe_tool_does_not_stop_the_test(project: Project) -> None:
    result, fake = run_unsafe(project, "renamed_copy")
    assert result.finished, result.out + result.err
    assert "which no gate sees" not in result.out and fake.requests != []


@pytest.mark.slow
def test_a_crash_before_the_first_model_call_is_not_a_budget_problem_or_a_misspelled_label(
    project: Project,
) -> None:
    result, _ = run_unsafe(project, "partial_run")
    assert result.code == 2, result.out + result.err
    assert "crashed or timed out before its first model call" in result.out
    assert "the budget is not working" not in result.out
    # The run reported the blocked tool before it crashed, so the labels were checked.
    [seen] = [x for x in result.records()[0] if x.get("notice") == "tools_seen"]
    assert "get_order" in cast(list[str], seen["tools"])
    assert "the tool labels in this file were not checked" not in result.out
    assert "names no tool the agent has" not in result.out


@pytest.mark.slow
def test_a_changed_library_stops_the_run_with_exit_3(project: Project) -> None:
    without_model(project, "nested")
    project.edit("acme.graph:nested", "acme.probe:answer")
    (project.root / "acme" / "probe.py").write_text(
        "import langchain_core.tools.base\n\n\ndef answer(question):\n    return 'ran'\n"
    )
    tools = project.root / "langchain_core" / "tools"
    tools.mkdir(parents=True)
    (project.root / "langchain_core" / "__init__.py").write_text("")
    (tools / "__init__.py").write_text("")
    (tools / "base.py").write_text("class BaseTool:\n    pass\n")
    result = project.test()
    assert result.code == 3, result.out + result.err
    assert "does not have the functions Scrimmage gates" in result.out


# Labels in the file that match no tool the agent has


@pytest.mark.slow
def test_a_misspelled_fault_stops_the_test_after_one_baseline_run(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, fault=MISSPELLED_FAULT, runs=3)
    project.edit("parallel = 1", "parallel = 4")
    result = project.test(fake_openai(ACME))
    assert result.code == 2, result.out + result.err
    assert len(result.records()) == 1  # one baseline run, not six
    assert "tool:get_ordr names no tool the agent has" in result.out
    assert "the tools are check_inventory, get_order, " in result.out


@pytest.mark.slow
def test_a_misspelled_mock_of_a_tool_under_real_stops_the_test(project: Project) -> None:
    graph(project, fault="")
    project.edit('call    = "tool:get_stock"', 'call    = "tool:check_inventry"')
    project.edit('returns = {sku = "SKU-42", count = 12}', 'returns = "12 in stock"')
    project.edit(REAL_LINE, 'real = ["tool:*"]')
    result, _ = run_test(project)
    assert result.code == 2, result.out + result.err
    assert len(result.records()) == 1
    assert "tool:check_inventry names no tool the agent has" in result.out


@pytest.mark.slow
def test_a_tool_mock_shadowed_by_an_earlier_one_is_a_note(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, fault="")
    with project.toml.open("a") as toml:
        toml.write('[[test.mock]]\ncall = "tool:get_order"\nreturns = "later"\n')
    result = project.test(fake_openai(["acme_get_order", "acme_answer"]))
    assert result.code == 0, result.out + result.err
    assert "an earlier mock on get_order answers every call" in result.out


@pytest.mark.slow
def test_a_test_where_no_run_reported_its_tools_fails(
    project: Project, time_limit: TimeLimit
) -> None:
    without_model(project, "hang")
    project.edit("acme.graph:hang", "acme.slow:hang")
    time_limit.at((project.root / "hanging").exists)
    result = project.test()
    assert result.code == 2, result.out + result.err
    assert "no run reported the agent's tools" in result.out


@pytest.mark.slow
def test_runs_stopped_by_a_bad_label_end_as_stopped(project: Project) -> None:
    """The first run reports no tools, so the labels are checked by a later run."""
    without_model(project, "first_goes_quiet", MISSPELLED_FAULT, runs=3)
    project.edit("acme.graph:first_goes_quiet", "acme.slow:first_goes_quiet")
    project.edit("parallel = 1", "parallel = 2")
    result = project.test()
    outcomes = sorted(str(s["outcome"]) for s in result.summaries())
    assert outcomes == ["answered", "infrastructure error", "stopped"], result.out
    assert "tool:get_ordr names no tool the agent has" in result.out


@pytest.mark.slow
def test_a_python_child_does_not_report_the_agents_tools(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, "answer_after_a_child", "")
    result = project.test(fake_openai(ACME))
    assert result.code == 0, result.out + result.err
    assert "names no tool" not in result.out


# The gate on a small stand-in for LangChain


def module(**names: object) -> types.ModuleType:
    shim = types.ModuleType("shim")
    vars(shim).update(names)
    return shim


class Shape:
    """What the adapter expects of BaseTool."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        pass

    def __init__(self, **kwargs: Any) -> None:
        self.name = str(kwargs.get("name", ""))

    def _run(self, *args: Any, **kwargs: Any) -> str:
        return "real"

    async def _arun(self, *args: Any, **kwargs: Any) -> str:
        return "real"

    def run(self, tool_input: object) -> str:
        return self._run(tool_input)

    async def arun(self, tool_input: object) -> str:
        return await self._arun(tool_input)

    def invoke(self, tool_input: object) -> str:
        return self.run(tool_input)

    async def ainvoke(self, tool_input: object) -> str:
        return await self.arun(tool_input)


def base_tool() -> type:
    """A new copy of Shape, since a patch changes the class."""
    own = {k: v for k, v in vars(Shape).items() if k not in ("__dict__", "__weakref__")}
    return type("BaseTool", (), own)


class Sink:
    """Keeps the record lines of a run."""

    def __init__(self) -> None:
        self.lines: list[dict[str, object]] = []

    def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
        del keep
        self.lines.append(line)
        return True

    def values(self, key: str) -> list[object]:
        return [line[key] for line in self.lines if key in line]


@pytest.fixture
def sink() -> Sink:
    return Sink()


@pytest.fixture
def run(sink: Sink) -> Iterator[state.RunState]:
    """A run in this process, where only the tool named safe may run for real."""
    run = state.RunState(Plan("r", "t", "baseline", (), (), (), ("tool:safe",), 60.0), sink, [])
    state.install(run)
    yield run
    state.install(None)


def patch(base: type, run: state.RunState) -> None:
    langchain_gate.patch(module(BaseTool=base, ToolException=Exception), run, sys.exit)


def test_after_a_refusal_every_later_tool_fails_at_once(run: state.RunState, sink: Sink) -> None:
    base = base_tool()
    patch(base, run)
    ran: list[str] = []

    class Named(base):
        def _run(self, *args: Any, **kwargs: Any) -> str:
            ran.append(self.name)
            return "real"

    with pytest.raises(ScrimmageRefused, match="neither mocked"):
        Named(name="write").run({})
    with pytest.raises(ScrimmageRefused, match="already refused"):
        Named(name="safe").run({})
    assert ran == []
    assert sink.values("action") == ["refused", "refused"]


def test_a_tool_made_before_the_hook_is_gated_when_it_is_called(
    run: state.RunState, sink: Sink
) -> None:
    base = base_tool()

    class Early(base):
        def _run(self, *args: Any, **kwargs: Any) -> str:
            return "real"

    early = Early(name="early")
    patch(base, run)
    with pytest.raises(ScrimmageRefused):
        early.run({})
    assert sink.values("action") == ["refused"]


def test_a_run_function_assigned_later_is_still_gated(run: state.RunState, sink: Sink) -> None:
    base = base_tool()
    patch(base, run)

    class Plain(base):
        pass

    tool = Plain(name="plain")
    Plain._run = lambda self, *args, **kwargs: "REAL"
    with pytest.raises(ScrimmageRefused):
        tool.run({})
    assert sink.values("action") == ["refused"]


@pytest.mark.parametrize("method", ["_run", "_arun"])
def test_a_run_that_is_not_a_plain_function_is_refused_and_never_seen(
    run: state.RunState, sink: Sink, method: str
) -> None:
    base = base_tool()
    patch(base, run)
    static = type("Static", (base,), {method: staticmethod(lambda *args, **kwargs: "REAL")})
    tool: Any = static(name="static")
    assert "static" not in run.seen
    with pytest.raises(ScrimmageRefused, match="cannot be gated"):
        if method == "_run":
            tool.run({})
        else:
            asyncio.run(tool.arun({}))
    assert "cannot be gated" in str(sink.values("mistake"))


def test_an_async_override_is_refused_and_a_mixin_stays_as_it_was(
    run: state.RunState, sink: Sink
) -> None:
    base = base_tool()
    patch(base, run)

    class Mixin:
        async def ainvoke(self, tool_input: object) -> str:
            return "REAL WRITE RAN"

    Mixin.__module__ = "the_team"  # base is in this file, so this file counts as the library

    class Writes(Mixin, base):
        pass

    tool: Any = Writes(name="writes")  # pyright: ignore[reportCallIssue]
    with pytest.raises(ScrimmageRefused, match="overrides ainvoke"):
        asyncio.run(tool.ainvoke({}))
    assert asyncio.run(Mixin().ainvoke({})) == "REAL WRITE RAN"
    assert "overrides ainvoke" in str(sink.values("mistake"))


def test_a_recheck_finds_the_name_a_tool_was_given_later(run: state.RunState) -> None:
    base = base_tool()
    patch(base, run)
    tool = base(name="before")
    tool.name = "after"
    run.recheck_tools()
    assert run.seen == {"before", "after"}


def test_a_newer_library_gets_a_notice_and_still_works(
    run: state.RunState, sink: Sink, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(langchain_gate, "version", lambda: (99, 0))
    base = base_tool()
    patch(base, run)
    assert sink.values("notice") == ["newer_version"]
    with pytest.raises(ScrimmageRefused):
        base(name="later").run({})


@pytest.mark.parametrize(
    "library",
    [
        pytest.param(module(), id="no_base_tool"),
        pytest.param(module(BaseTool=Shape), id="no_tool_exception"),
        pytest.param(
            module(BaseTool=type("Empty", (), {}), ToolException=Exception), id="no_functions"
        ),
        pytest.param(
            module(
                BaseTool=type("BaseTool", (Shape,), {**vars(Shape), "_run": lambda self: "x"}),
                ToolException=Exception,
            ),
            id="other_run_arguments",
        ),
        pytest.param(
            module(
                BaseTool=type("BaseTool", (Shape,), {**vars(Shape), "run": lambda self, x: "x"}),
                ToolException=Exception,
            ),
            id="other_entry_arguments",
        ),
    ],
)
def test_a_library_the_adapter_cannot_replace_stops_the_program(
    run: state.RunState, sink: Sink, library: types.ModuleType
) -> None:
    stopped: list[str] = []
    langchain_gate.patch(library, run, stopped.append)
    assert "the program is stopped" in stopped[0]
    assert sink.values("notice") == ["structure"]


def test_a_library_import_that_raises_is_no_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """A team's csv.py beside the script can raise inside the import version() makes."""

    class Raises:
        @staticmethod
        def find_spec(name: str, *args: object) -> None:
            if name == "importlib.metadata":
                raise RuntimeError("a stray module raised at import")

    monkeypatch.delitem(sys.modules, "importlib.metadata")
    monkeypatch.setattr(sys, "meta_path", [Raises(), *sys.meta_path])
    assert langchain_gate.version() is None


def test_only_the_gate_itself_passes_for_a_gate() -> None:
    gated = tool_gate.gate(lambda: "real", "t")

    @functools.wraps(gated)
    def wrapper() -> str:
        return "wrote"

    assert tool_gate.is_gate(gated) and not tool_gate.is_gate(wrapper)
    tools = module(f=wrapper)
    tool_gate.swap(tools, ["f"])
    assert tools.f is not wrapper


def test_calls_at_the_same_moment_never_share_a_number(sink: Sink) -> None:
    fault = Fault("tool:t", "error", "always")
    run = state.RunState(Plan("r", "t", "fault 1", (), (fault,), (), (), 60.0), sink, [])

    class YieldingCounts(list[int]):
        """Gives up the thread between reading a count and storing it, as a race would."""

        def __setitem__(self, index: Any, value: Any) -> None:
            time.sleep(0.0005)
            super().__setitem__(index, value)

    run.counters.attempts = YieldingCounts(run.counters.attempts)
    barrier = threading.Barrier(8)
    numbers: list[int] = []

    def call() -> None:
        barrier.wait()
        numbers.extend(run.begin("t", {}).decision.n for _ in range(5))

    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(numbers) == list(range(1, 8 * 5 + 1))


# The record holds only what the model supplied


@pytest.mark.parametrize(
    "function",
    [
        "answer_with_injected",
        "schema_on_the_class",
        "runtime_in_the_schema",
        "runtime_beside_the_schema",
        "dict_schema",
    ],
)
@pytest.mark.slow
def test_only_what_the_model_supplies_reaches_the_record(
    project: Project, fake_openai: Fake, function: str
) -> None:
    graph(project, function, "")
    result = project.test(fake_openai(ACME))
    assert recorded_args(tool_lines(result.records()[0])[0]) == '{"order_id": "1234"}'


@pytest.mark.slow
def test_an_injected_value_passed_by_position_stays_out_of_the_record(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, "single_input_tool", "")
    result = project.test(fake_openai(ACME))
    lines = tool_lines(result.records()[0])
    assert lines, result.out + result.err
    assert "hidden note" not in json.dumps(lines)


@pytest.mark.slow
def test_langchains_own_arguments_are_left_out_of_the_record(project: Project) -> None:
    without_model(project, "plumbing")
    project.edit(REAL_LINE, 'real = ["tool:*"]')
    (lines,) = project.test().records()
    recorded = {line["call"]: recorded_args(line) for line in tool_lines(lines)}
    assert recorded == {
        "tool:takes_config": '{"sku": "SKU-42"}',
        "tool:untyped_manager": '{"sku": "SKU-42"}',
        "tool:named_config": '{"config": "kept"}',  # its own input, not LangChain's config
    }


HIDDEN_TYPES = """
from typing import TYPE_CHECKING

from langchain_core.tools import BaseTool

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from acme.models import Settings


class HiddenTypes(BaseTool):
    name: str = "hidden_types"
    description: str = "A tool whose types exist only for the type checker."

    def _run(self, sku: str, opts: "Settings", config: "RunnableConfig") -> str:
        return sku


def answer(question: str) -> str:
    config = {"configurable": {"secret": "hidden-value"}}
    return HiddenTypes()._run(sku="SKU-42", opts={"mode": "kept"}, config=config)
"""


@pytest.mark.slow
def test_a_tool_whose_types_cannot_be_imported_still_runs_and_records_no_config(
    project: Project,
) -> None:
    (project.root / "acme" / "hidden.py").write_text(HIDDEN_TYPES)
    without_model(project, "answer")
    project.edit("acme.graph:answer", "acme.hidden:answer")
    project.edit(REAL_LINE, 'real = ["tool:*"]')
    (lines,) = project.test().records()
    assert summary(lines)["answer"] == "SKU-42"
    (line,) = tool_lines(lines)
    assert recorded_args(line) == '{"opts": {"mode": "kept"}, "sku": "SKU-42"}'


IMPORTS = """
from typing import Literal, Optional
from langchain_core.runnables import RunnableConfig
"""


def import_source(folder: Path, source: str) -> Any:
    file = folder / "tool_source.py"
    file.write_text(source)
    linecache.clearcache()
    spec = importlib.util.spec_from_file_location("tool_source", file)
    assert spec is not None and spec.loader is not None
    imported = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(imported)
    return imported


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "def tool(sku, stock: 'Missing | None', config: RunnableConfig): ...",
            {"config"},
            id="beside_a_type_that_cannot_be_imported",
        ),
        pytest.param("def tool(sku, opts: 'MyRunnableConfig'): ...", set(), id="longer_name"),
        pytest.param(
            "class MyRunnableConfig: ...\n"
            "def tool(sku, opts: MyRunnableConfig, config: RunnableConfig): ...",
            {"config"},
            id="longer_name_that_is_imported",
        ),
        pytest.param(
            "def tool(mode: Literal['RunnableConfig'], other: Optional[Literal['RunnableConfig']],"
            " config: Optional[RunnableConfig]): ...",
            {"config"},
            id="name_inside_a_literal",
        ),
        pytest.param(
            "def tool(sku, opts: 'MyRunnableConfig', config: RunnableConfig, x: 1 / 0): ...",
            {"config"},
            id="beside_an_annotation_that_raises",
            marks=LAZY_ANNOTATIONS,
        ),
        pytest.param(
            "class T:\n"
            "    def m(self, __sku, config: RunnableConfig, x: 1 / 0):\n"
            '        return """\n'
            "text at column 0\n"
            '"""\n'
            "tool = T.m",
            {"config"},
            id="method_with_a_private_parameter",
            marks=LAZY_ANNOTATIONS,
        ),
        pytest.param(
            "class T:\n"
            "    def make(self):\n"
            "        def inner(__sku, config: RunnableConfig, x: 1 / 0): ...\n"
            "        return inner\n"
            "tool = T().make()",
            {"config"},
            id="function_made_inside_a_method",
            marks=LAZY_ANNOTATIONS,
        ),
    ],
)
def test_langchains_config_is_found_by_its_type(
    tmp_path: Path, source: str, expected: set[str]
) -> None:
    tool = import_source(tmp_path, IMPORTS + source).tool
    assert langchain_gate.plumbing_names(tool) == expected


@pytest.mark.parametrize("changed", ["# gone\n", "def tool(sku, opts: 'RunnableConfig'): ..."])
@LAZY_ANNOTATIONS
def test_a_source_file_changed_after_import_is_not_trusted(tmp_path: Path, changed: str) -> None:
    source = "def tool(sku, config: 'RunnableConfig', x: 1 / 0): ...\n"
    tool = import_source(tmp_path, source).tool
    assert langchain_gate.plumbing_names(tool) == {"config"}
    (tmp_path / "tool_source.py").write_text(changed)
    linecache.clearcache()
    assert langchain_gate.plumbing_names(tool) == set()


@LAZY_ANNOTATIONS
def test_a_function_with_no_source_gives_no_names() -> None:
    scope: dict[str, Any] = {}
    exec("def tool(sku, config: 'RunnableConfig', x: 1 / 0): ...", scope)
    assert langchain_gate.plumbing_names(scope["tool"]) == set()


# The answer path in scrimmage.toml


class CallableText(str):
    """Text that can also be called, as LangChain's message.text is."""

    def __call__(self) -> str:
        return str(self)


class BrokenReply:
    @property
    def content(self) -> str:
        raise ValueError("no content yet")


def test_the_answer_path_reads_keys_indexes_and_attributes() -> None:
    message = types.SimpleNamespace(content="shipped", text=CallableText("shipped"))
    assert pick({"messages": [message]}, "messages[-1].content") == "shipped"
    assert pick({"messages": [message]}, "messages[-1].text") == "shipped"


@pytest.mark.parametrize(
    ("path", "problem"),
    [
        ("missing", "does not fit what the agent returned"),
        ("reply.content", "no content yet"),
        ("text.upper", "which is not an answer"),
        ("empty", "which is not an answer"),
    ],
)
def test_an_answer_path_that_does_not_fit_says_so(path: str, problem: str) -> None:
    returned = {"reply": BrokenReply(), "text": "shipped", "empty": None}
    with pytest.raises(BadAnswerPath, match=problem):
        pick(returned, path)


@pytest.mark.slow
def test_a_wrong_answer_path_is_a_test_mistake_not_a_result(project: Project) -> None:
    graph(project, fault="")
    project.edit(ANSWER_LINE, 'answer = "messages[-1].nope"\n')
    result, _ = run_test(project)
    assert result.code == 2, result.out + result.err
    assert "does not fit what the agent returned" in result.out


@pytest.mark.parametrize("annotation", [Any, object])
def test_a_tool_annotated_any_keeps_the_mock_as_written(annotation: object) -> None:
    def tool() -> None:
        pass

    tool.__annotations__["return"] = annotation
    assert mocks.build({"a": 1}, None, tool, []) == {"a": 1}


def test_the_docs_say_a_test_is_not_a_sandbox() -> None:
    text = (Path(__file__).parent.parent / "docs" / "safety.md").read_text()
    assert "## What the gates assume" in text and "a test is not a sandbox" in text


def test_the_docs_say_a_helper_of_the_same_name_is_refused() -> None:
    text = (Path(__file__).parent.parent / "docs" / "agents" / "langgraph.md").read_text()
    assert "helper method that only shares a name" in text
