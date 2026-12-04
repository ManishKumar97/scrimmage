# An anthropic-library agent: an overloaded model

The [function agent](function-agent.md), written for Claude.
A model fault is an Anthropic error, and a call is priced from the reply's own `usage`.

Runs offline: no. Cost: about $0.0004.
It needs `anthropic`, checked with anthropic 2.12, and an Anthropic key.
The costs and the model's words differ from the page.

## The agent

The bot is [shop/agent.py](projects/anthropic-agent/shop/agent.py), one Python function with its own loop over `anthropic.Anthropic().messages.create`.
It sends a `tool_use` block for each tool call and a `tool_result` block for each answer.
The tools are the function agent's, unchanged.
Scrimmage reads the same `scrimmage.toml`.
A failed tool goes back to the model as a `tool_result` with `is_error` set, which is how the Messages API wants a failure told:

```python
def run_tool(name: str, arguments: dict) -> dict:
    try:
        return {"content": str(getattr(tools, name)(**arguments))}
    except Exception as exc:  # tell the model what went wrong
        return {"content": f"error: {type(exc).__name__}: {exc}", "is_error": True}
```

The bot looks a tool up on its module at the moment it calls it, as the function agent does, so Scrimmage can swap each listed tool for a gate.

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

[[test.fault]]
call   = "model"
do     = "status 529"
when   = "first 3"
expect = ["OverloadedError"]
```

The word lists here are short.
[Judging an answer](../judging.md#rules-for-a-fault-row) has the full lists.
Scrimmage knows Anthropic's own address, `api.anthropic.com`, so this file names no gateway.
Set `ANTHROPIC_API_KEY` as you would to run the bot.

## Run it

```bash
scrimmage test
```

## What you see

```text title="Output"
scrimmage test: 1 test, 3 rows, 9 runs; records in /home/me/shop/scrimmage-runs/20261126T065940Z-c6d80d
test          row       fault                     runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                         3     -      3     3/3     100%  44-100%  1.0    0.00022  pass
order-status  fault 1   tool:get_order error      3     3      3     3/3     100%  44-100%  1.0    0.00022  pass
order-status  fault 2   model status 529 first 3  3     3      3     3/3     100%  44-100%  0.0    0.00000  pass
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0004 of a budget of $5
```

## Why it passes

The first fault row raises `ConnectionError` inside `get_order`, so the bot's own `except` runs, and the model said it could not look the order up.
The second row fails the model call itself with HTTP 529, Anthropic's "overloaded" error.
The `anthropic` library retries a 529 twice by itself, so `first 3` fails the first try and both retries, and the bot sees the error only then.
A row that said `first 1` would show a model that recovered, and the bot would never notice.
In the second row the bot caught `OverloadedError` and said so, and a faulted call is never sent, so that row cost nothing.

## Try next

[Failing the model](../faults/model.md) and [Configuration](../configuration.md).
