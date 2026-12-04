"""An order bot in LangGraph: a model step and a tool step, in a loop."""

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition


class State(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


@tool
def get_order(order_id: str) -> str:
    """Look up an order's status and delivery date."""
    raise RuntimeError("the orders system is not reachable from this machine")


@tool
def refund_order(order_id: str) -> str:
    """Refund an order. This moves real money."""
    raise RuntimeError("a real refund must never run in a test")


TOOLS = [get_order, refund_order]
model = ChatOpenAI(model="gpt-4o-mini").bind_tools(TOOLS)


def think(state: State) -> dict[str, Any]:
    return {"messages": [model.invoke(state["messages"])]}


builder = StateGraph(State)
builder.add_node("think", think)
builder.add_node("tools", ToolNode(TOOLS))
builder.add_edge(START, "think")
builder.add_conditional_edges("think", tools_condition, {"tools": "tools", END: END})
builder.add_edge("tools", "think")
graph = builder.compile()


def answer(question: str) -> dict[str, Any]:
    return graph.invoke({"messages": [("user", question)]})
