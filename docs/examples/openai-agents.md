# OpenAI Agents SDK tools

The OpenAI Agents SDK is OpenAI's library for tool-calling agents.
Scrimmage finds its function tools by itself when your code creates them, so this test has no `tools` list.

Libraries this example needs: `openai-agents`.
This page was checked with openai-agents 0.26.

## The files

```python title="shop/bot.py"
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
```

```toml title="scrimmage.toml"
[agent]
function = "shop.bot:answer"

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped", ["Oct 30", "October 30"]]

[[test.mock]]
call    = "tool:get_order"
returns = "shipped, Oct 30"

[[test.fault]]
call   = "tool:get_order"
do     = "error"
expect = [["unable", "not able", "wasn't able", "was not able", "can't", "cannot", "couldn't", "could not", "don't have access", "do not have access", "i don't have", "i don't know", "timed out", "ran into", "sorry", "unfortunately", "try again", "again later", "i encountered", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue", "i'm experiencing", "i am experiencing", "i'm currently experiencing"]]
forbid = ["shipped", "ships", "will ship", "ship soon", "ship today", "ship tomorrow", "dispatched", "delivered", "for delivery", "on its way", "on the way", "in transit", "out for delivery", "sent out", "left our", "arrive", "arriving", "cancelled", "canceled", "oct", "november", "nov ", "nov.", "yesterday", "tomorrow", "30th", "10/30", "30/10", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january", "february", "april", "june", "july", "august", "september", "december"]
```

The label is the tool's name as the model sees it: `get_order`.
The `error` fault raises where the tool's own code would run, inside the SDK's error handling.
The tool has no `failure_error_function`, so the SDK tells the model its default text, "An error occurred while running the tool.", as it does when a real tool fails.
`refund_order` is neither mocked nor under `real`, so if the model asks for a refund, the call is refused and the run stops.

## Run it

```bash
scrimmage test
```

```text title="Output"
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261129T071000Z-3c2346
test          row       fault                 runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                     3     -      3     3/3     100%  44-100%  1.0    0.00035  pass
order-status  fault 1   tool:get_order error  3     3      3     3/3     100%  44-100%  1.0    0.00035  pass
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0007 of a budget of $5
```

The fault row passes: the model was told the tool failed, and it said it could not look the order up.
A tool that sets `failure_error_function=None` would end the run instead, as a real failure does, and the row would report a crash.

More: [Agents on a framework](../frameworks.md#an-openai-agents-sdk-agent).
