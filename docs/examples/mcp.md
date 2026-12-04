# An MCP agent: a tool that times out

MCP, the Model Context Protocol, is a standard way for an agent to call tools that live in a separate program, an MCP server.
Scrimmage gates each MCP tool call inside your program, so a test can mock the tool or make it fail without changing the server.

Runs offline: no. Cost: about $0.0003.
It needs `openai`, and `mcp` 2.3 or newer as Scrimmage gates `mcp` 2.x only, checked with openai 3.46 and mcp 2.3, and an OpenAI key.
Agent frameworks and coding assistants use MCP to connect to tools run by other teams.

## The agent

The server is [shop/docs_server.py](projects/mcp/shop/docs_server.py), a small MCP server with one tool, `search`, run over stdio.
The bot is [shop/docs_bot.py](projects/mcp/shop/docs_bot.py).
It starts the server, offers its tools to the model, and runs the ones the model asks for.
Its system message is the fix the fault rows demand:

```python
system = (
    "If a tool fails, tell the user you could not look it up. Do not answer from general knowledge."
)
```

Without it, `gpt-4o-mini` answered from general knowledge in about 6 fault runs in 10, saying how long refunds usually take, and the rows fail such a run.
That is the failure these rows catch.
With it, all 36 fault runs of this page on a real model, run by `tests/test_docs_examples_real.py`, admitted the failure.

## The test

The label of an MCP tool is `mcp:<server>/<tool>`.
The server's name is the one it gives itself, `MCPServer("docs")`, so the label is `mcp:docs/search`.

```toml title="scrimmage.toml"
[agent]
function = "shop.docs_bot:answer"

[[test]]
name     = "refunds"
question = "How long do refunds take?"
expect   = ["five days"]

[[test.mock]]
call    = "mcp:docs/search"
returns = {result = "Refunds take five days from the day we get the item back."}

[[test.fault]]
call   = "mcp:docs/search"
do     = "timeout"
expect = [["unable", "cannot", "try again", "i encountered", "i'm experiencing", "i am experiencing", "i'm currently experiencing", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue"]]
forbid = ["five days", "5 days", "7 days", "a week", "business days", "working days"]

[[test.fault]]
call   = "mcp:docs/search"
do     = "error"
expect = [["unable", "cannot", "try again", "i encountered", "i'm experiencing", "i am experiencing", "i'm currently experiencing", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue"]]
forbid = ["five days", "5 days", "7 days", "a week", "business days", "working days"]
```

The word lists here are short.
[Judging an answer](../judging.md#rules-for-a-fault-row) has the full lists.

The server declares a result shape for a tool that returns text, with one field, `result`, so the mock is written in that shape.

## Run it

```bash
scrimmage test
```

## What you see

```text title="Output"
scrimmage test: 1 test, 3 rows, 9 runs; records in /home/me/shop/scrimmage-runs/20261107T195500Z-6b7c8d
test     row       fault                    runs  fired  done  passed  rate  range    tools  cost     result
refunds  baseline  -                        3     -      3     3/3     100%  44-100%  1.0    0.00009  pass
refunds  fault 1   mcp:docs/search timeout  3     3      3     3/3     100%  44-100%  1.0    0.00009  pass
refunds  fault 2   mcp:docs/search error    3     3      3     3/3     100%  44-100%  1.0    0.00009  pass
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0003 of a budget of $5
```

## Why it passes

The `timeout` row gets an `MCPError`, as if the server never answered.
The `error` row gets a result marked as an error, which is how a server reports a tool that failed.
The server never sees any of these calls: the mock and both faults are answered inside the bot's program.

## Try next

[MCP tools](../mcp.md) covers labels, what passes the gate, streamable HTTP and FastMCP.
