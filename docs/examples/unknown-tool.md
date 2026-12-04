# An MCP agent: a tool that disappears

Every agent that runs a loop of model calls and tool calls has to handle one more case: the model asks for a tool the agent does not have.
Scrimmage's `unknown tool` fault makes the model ask for such a tool, so a test can show what your agent does.

Runs offline: no. Cost: under $0.001 a command, on `gpt-4o-mini`.
It needs `openai` and `mcp` 2.3 or newer, checked with openai 3.46 and mcp 2.3, and an OpenAI key.

## Why this fault exists

An MCP server that declared the `listChanged` capability sends `notifications/tools/list_changed` when its list of tools changes, so a tool the model was offered can be gone by the next call.
The source is the MCP specification's [tools page](https://modelcontextprotocol.io/specification/2026-07-28/server/tools), section List Changed Notification.
Under the 2026-07-28 version the server sends it only to a client that opened a `subscriptions/listen` stream with `toolsListChanged: true`.
The [fault catalog](../fault-catalog.toml) holds the full source and the other documented cause, which has [its own example](unknown-tool-result.md).

## The agent

The server, [shop/docs_server.py](projects/unknown-tool/shop/docs_server.py), has two tools.
When `search` runs, it removes `fetch` from its list and sends `notifications/tools/list_changed`.
It is written with the library's low-level `Server`, so that it declares the `listChanged` capability first, as the specification requires.
The session runs at protocol version 2025-11-25, the version whose page has the server send the notification to any client once it declared the capability.

The bot, [shop/docs_bot.py](projects/unknown-tool/shop/docs_bot.py), lists the server's tools for the model, and lists them again after the server says they changed.
It runs a tool by looking its name up in the list it holds:

```python
async def run_tool(session: ClientSession, tools: dict[str, Any], name: str, arguments: str) -> str:
    tool = tools[name]
```

## The test

The test runs the real server, so `search` is listed under `real`.
The fault row replaces the model's second reply with a call to a tool the request does not offer.
Scrimmage picks the tool: `fetch`, which the first request offered and the second does not.
It sends nothing to a model for that reply.

```toml title="scrimmage.toml"
[agent]
function = "shop.docs_bot:answer"
real     = ["mcp:docs/search"]

[[test]]
name     = "refunds"
question = "How long do refunds take?"
expect   = ["five days"]

[[test.fault]]
call   = "model"
model  = "gpt-4o-mini"
do     = "unknown tool"
when   = "call 2"
```

## Run it

```bash
scrimmage test
```

## What you see

```text title="Output"
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261125T042243Z-0ca936
test     row       fault                                runs  fired  done  passed  rate  range    tools  cost     result
refunds  baseline  -                                    3     -      3     3/3     100%  44-100%  1.0    0.00009  pass
refunds  fault 1   model gpt-4o-min...nown tool call 2  3     3      0     0/3     0%    0-56%    1.0    0.00007  fail
full name: refunds fault 1: model gpt-4o-mini unknown tool call 2
range: a 95% Wilson interval, from these runs alone
fail: refunds fault 1: 0/3 passed, pass_rate is 1
  3 runs: crashed: /home/me/shop/scrimmage-runs/20261125T042243Z-0ca936/run-a1286b58c6e5.log, /home/me/shop/scrimmage-runs/20261125T042243Z-0ca936/run-038b728131e4.log, /home/me/shop/scrimmage-runs/20261125T042243Z-0ca936/run-b88c72dc53fe.log
model calls cost $0.0002 of a budget of $5
note: refunds fault 1: 3 crashed
```

The baseline passes: the model searched, the server retired `fetch`, and the bot listed the tools again.
The fault row fails, and every run crashed.
In the second reply the model asked for `fetch`, the bot's list does not hold it, and `tools[name]` raised `KeyError: 'fetch'`, the last error in each crashed run's log.
A model can ask for a tool from a list it was given a moment ago, so a bot that trusts its own list can crash the same way in production.

## Fix the bot

Answer the model with an error, the way the bot already does for a tool that fails:

```diff title="shop/docs_bot.py"
-    tool = tools[name]
+    if name not in tools:
+        return f"error: no tool named {name}"
+    tool = tools[name]
```

```bash
scrimmage test
```

```text title="Output"
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261125T042305Z-a8e5f1
test     row       fault                                runs  fired  done  passed  rate  range    tools  cost     result
refunds  baseline  -                                    3     -      3     3/3     100%  44-100%  1.0    0.00009  pass
refunds  fault 1   model gpt-4o-min...nown tool call 2  3     3      3     3/3     100%  44-100%  1.0    0.00009  pass
full name: refunds fault 1: model gpt-4o-mini unknown tool call 2
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0002 of a budget of $5
```

Now the model gets a tool message that starts with "error".
It already holds the search result, so it answers from that.
The fault row has no rule of its own, so the test's `expect` judges it, and a bot that answers "five days" passes.

## What this row does

The agent must answer the model with an error and go on.
It must not crash, loop, or run something else.
`unknown tool` builds the model's reply, so nothing is sent and the line costs nothing.
The fault says what the model asked for, not why a real model would ask.
The full rules for the tool it names are in [`unknown tool`](../reference/providers.md#unknown-tool).

## Try next

[A tool result that names a tool](unknown-tool-result.md) and [Failing the model](../faults/model.md).
