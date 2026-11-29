"""The tool shape deepagents builds runs through LangGraph's ToolNode, and the gate sees it.

deepagents makes its tools with StructuredTool.from_function and builds its agent with
langchain.agents.create_agent, whose ToolNode runs them. This file builds that shape from
LangChain and LangGraph alone, so the repo does not depend on deepagents, and fails if a
LangChain change ungates it.
"""

import pytest

from conftest import ACME, Project
from fakes.openai_server import FakeOpenAI
from test_langgraph import Fake, graph, row, tool_lines

SHAPED = "answer_deepagents_shaped"


@pytest.mark.design("adapter.toolnode_fault_and_mock")
@pytest.mark.slow
def test_a_structured_tool_in_an_agent_graph_takes_a_mock_and_a_fault(
    project: Project, fake_openai: Fake
) -> None:
    graph(project, SHAPED)
    result = project.test(fake_openai(ACME))
    base = row(result, "baseline")
    assert [(x["call"], x["action"]) for x in tool_lines(base)] == [
        ("tool:get_order", "mock"),
        ("tool:get_stock", "mock"),
    ]
    fault = row(result, "fault 1")
    assert fault[-1]["summary"]["fault_fired"] is True  # type: ignore[index]
    assert (tool_lines(fault)[0]["call"], tool_lines(fault)[0]["action"]) == (
        "tool:get_order",
        "fault",
    )


@pytest.mark.design("adapter.toolnode_refusal")
@pytest.mark.slow
def test_an_unlisted_structured_tool_is_refused_and_never_runs(project: Project) -> None:
    graph(project, SHAPED, "")
    fake = FakeOpenAI(["acme_refund_order", "acme_answer"])
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    assert result.code == 2
    assert {s["outcome"] for s in result.summaries()} == {"refused call"}
    assert "must never run" not in result.out
    (line,) = tool_lines(result.records()[0])
    assert (line["call"], line["action"]) == ("tool:refund_order", "refused")


@pytest.mark.design("adapter.toolnode_real_call")
@pytest.mark.slow
def test_the_tool_a_real_line_lets_through_is_called_by_toolnode(project: Project) -> None:
    """Not a direct _run call: ToolNode is on the stack of the function that ran."""
    graph(project, SHAPED, "")
    fake = FakeOpenAI(["acme_check_inventory", "acme_answer"])
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    (line,) = tool_lines(result.records()[0])
    assert (line["call"], line["action"]) == ("tool:check_inventory", "real")
    assert "SKU-42: through ToolNode" in str(line["result"]), line
