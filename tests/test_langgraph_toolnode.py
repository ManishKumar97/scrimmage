"""Tests of an agent shaped like one that deepagents builds, made with LangChain and LangGraph.

Its tools come from StructuredTool.from_function, and LangGraph's ToolNode runs them.
"""

import pytest

from conftest import ACME, Project
from test_langgraph import Fake, graph, row, run_test, summary, tool_lines

pytestmark = pytest.mark.slow

AGENT = "answer_deepagents_shaped"


def test_a_structured_tool_takes_a_mock_and_a_fault(project: Project, fake_openai: Fake) -> None:
    graph(project, AGENT)
    result = project.test(fake_openai(ACME))
    assert [(x["call"], x["action"]) for x in tool_lines(row(result, "baseline"))] == [
        ("tool:get_order", "mock"),
        ("tool:get_stock", "mock"),
    ]
    fault = row(result, "fault 1")
    first_call = tool_lines(fault)[0]
    assert (first_call["call"], first_call["action"]) == ("tool:get_order", "fault")
    assert summary(fault)["fault_fired"] is True


def test_an_unlisted_structured_tool_is_refused_and_never_runs(project: Project) -> None:
    graph(project, AGENT, fault="")
    result, _ = run_test(project, ["acme_refund_order", "acme_answer"])
    assert result.code == 2
    assert [x["outcome"] for x in result.summaries()] == ["refused call"]
    assert "must never run" not in result.out
    [line] = tool_lines(result.records()[0])
    assert (line["call"], line["action"]) == ("tool:refund_order", "refused")


def test_a_tool_listed_under_real_is_run_by_toolnode(project: Project) -> None:
    graph(project, AGENT, fault="")
    result, _ = run_test(project, ["acme_check_inventory", "acme_answer"])
    [line] = tool_lines(result.records()[0])
    assert (line["call"], line["action"]) == ("tool:check_inventory", "real")
    assert "SKU-42: through ToolNode" in str(line["result"])
