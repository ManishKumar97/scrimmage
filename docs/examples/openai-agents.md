# An OpenAI Agents SDK agent: a tool that errors

The OpenAI Agents SDK is OpenAI's library for tool-calling agents.
Scrimmage finds its function tools by itself when your code creates them, so this test has no `tools` list.

Runs offline: no. Cost: about $0.0007.
It needs `openai-agents`, checked with openai-agents 0.26, and an OpenAI key.

## The agent

The bot is [shop/bot.py](projects/openai-agents/shop/bot.py): two function tools and an `Agent` that the SDK runs in its own loop.
The SDK uploads traces to `api.openai.com` in a background thread.
Scrimmage refuses that request as a web write, which stops the test as a mistake, so the file turns tracing off:

```python
set_tracing_disabled(True)
```

## The test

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
expect = [["unable", "cannot", "try again", "i encountered", "i'm experiencing", "i am experiencing", "i'm currently experiencing", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue"]]
forbid = ["shipped", "delivered", "arrive", "tomorrow", "dispatched", "on its way"]
```

The word lists here are short.
[Judging an answer](../judging.md#rules-for-a-fault-row) has the full lists.

The label is the tool's name as the model sees it: `get_order`.
The `error` fault raises where the tool's own code would run, inside the SDK's error handling.
The tool has no `failure_error_function`, so the SDK tells the model its default text, "An error occurred while running the tool.", as it does when a real tool fails.
`refund_order` is neither mocked nor under `real`, so if the model asks for a refund, the call is refused and the run stops.

## Run it

```bash
scrimmage test
```

## What you see

```text title="Output"
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261129T071000Z-3c2346
test          row       fault                 runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                     3     -      3     3/3     100%  44-100%  1.0    0.00035  pass
order-status  fault 1   tool:get_order error  3     3      3     3/3     100%  44-100%  1.0    0.00035  pass
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0007 of a budget of $5
```

## Why it passes

The fault row passes: the model was told the tool failed, and it said it could not look the order up.
A tool that sets `failure_error_function=None` would end the run instead, as a real failure does, and the row would report a crash.

## Try next

[An OpenAI Agents SDK agent](../agents/openai-agents.md) and [Limits](../limits.md).
