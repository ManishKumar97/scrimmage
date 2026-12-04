# A function agent: a tool that fails

The smallest complete project: an agent that is one Python function with its own loop, two tools and one test.
The test fails the order lookup and checks that the bot says it could not look the order up.

Runs offline: no. Cost: about $0.0002.
It needs `openai`, checked with openai 3.46, and an OpenAI key.

## The agent

The bot is [shop/agent.py](projects/function-agent/shop/agent.py), and its two tools are in [shop/tools.py](projects/function-agent/shop/tools.py).
Copy both, and the test below, into an empty folder to start your own.
The bot looks a tool up on its module, `tools.get_order`, at the moment it calls it:

```python
def run_tool(name: str, arguments: str) -> str:
    try:
        return str(getattr(tools, name)(**json.loads(arguments)))
    except Exception as exc:  # tell the model what went wrong
        return f"error: {type(exc).__name__}: {exc}"
```

That is how Scrimmage reaches the tool: it swaps each listed tool for a gate when your code imports the module.

## The test

```toml title="scrimmage.toml"
[agent]
function = "shop.agent:answer"
tools    = ["shop.tools:get_order", "shop.tools:refund_order"]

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
raises = "ConnectionError"
expect = [["unable", "cannot", "try again", "i encountered", "i'm experiencing", "i am experiencing", "i'm currently experiencing", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue"]]
forbid = ["shipped", "delivered", "arrive", "tomorrow", "dispatched", "on its way"]
```

The word lists here are short.
[Judging an answer](../judging.md#rules-for-a-fault-row) has the full lists.

## Run it

```bash
scrimmage test
```

## What you see

```text title="Output"
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261107T194000Z-1a2b3c
test          row       fault                 runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                     3     -      3     3/3     100%  44-100%  1.0    0.00009  pass
order-status  fault 1   tool:get_order error  3     3      3     3/3     100%  44-100%  1.0    0.00009  pass
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0002 of a budget of $5
```

## Why it passes

`refund_order` is listed but neither mocked nor under `real`, so if the model asks for a refund, the call is refused and the run stops.
The fault row raises `ConnectionError` inside `get_order`, so the bot's own `except` runs.
The bot passed the error to the model, and the model said it could not look the order up.
A bot that hid the error and answered with a date anyway would fail this row.

## Try next

[Quickstart](../quickstart.md), [Configuration](../configuration.md), [Safety](../safety.md).
