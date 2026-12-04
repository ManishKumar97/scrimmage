"""An order bot on the OpenAI Agents SDK: function tools that the SDK runs in its own loop."""

import asyncio

from agents import Agent, Runner, function_tool, set_tracing_disabled

# The SDK uploads traces to api.openai.com in a background thread. Scrimmage refuses that
# request as a web write, which stops the test as a mistake, so a test turns tracing off.
set_tracing_disabled(True)


@function_tool
async def get_order(order_id: str) -> str:
    """Look up an order's status and delivery date."""
    raise RuntimeError("the orders system is not reachable from this machine")


@function_tool
def refund_order(order_id: str) -> str:
    """Refund an order. This moves real money."""
    raise RuntimeError("a real refund must never run in a test")


agent = Agent(
    name="Shop",
    instructions="Answer order questions from the tools.",
    model="gpt-4o-mini",
    tools=[get_order, refund_order],
)


def answer(question: str) -> str:
    return str(asyncio.run(Runner.run(agent, question)).final_output)
