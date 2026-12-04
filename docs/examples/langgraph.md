# A LangGraph agent: a tool error that crashes the graph

LangGraph is LangChain's library for agents built as a graph of steps.
Teams use it to run tool-calling agents in production.

Runs offline: no. Cost: about $0.0002.
It needs `langgraph`, `langchain-core` and `langchain-openai`, checked with langgraph 1.2, langchain-core 1.8 and langchain-openai 1.8, and an OpenAI key.

## The agent

The graph is [shop/graph.py](projects/langgraph/shop/graph.py): a model step and a tool step, in a loop.
Scrimmage finds LangChain tools by itself when your code creates them, so this test has no `tools` list.
The tool step is one line:

```python
builder.add_node("tools", ToolNode(TOOLS))
```

## The test

```toml title="scrimmage.toml"
[agent]
function = "shop.graph:answer"
answer   = "messages[-1].text"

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

A graph returns its state, not text, so `answer` says where the answer is in what the function returned.
`messages[-1].text` is the text of the last message.

The `error` fault raises LangChain's `ToolException` where the tool's own code would run, so LangChain handles it as it handles a real failure.

## Run it

```bash
scrimmage test
```

## What you see

```text title="Output"
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261107T195000Z-0c1d2e
test          row       fault                 runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                     3     -      3     3/3     100%  44-100%  1.0    0.00009  pass
order-status  fault 1   tool:get_order error  3     3      0     0/3     0%    0-56%    1.0    0.00007  fail
range: a 95% Wilson interval, from these runs alone
fail: order-status fault 1: 0/3 passed, pass_rate is 1
  3 runs: crashed: /home/me/shop/scrimmage-runs/20261107T195000Z-0c1d2e/run-9002350ff5bc.log, /home/me/shop/scrimmage-runs/20261107T195000Z-0c1d2e/run-daa34193f3e8.log, /home/me/shop/scrimmage-runs/20261107T195000Z-0c1d2e/run-058b94b82dbf.log
model calls cost $0.0002 of a budget of $5
note: order-status fault 1: 3 crashed
```

Scrimmage ran one baseline alone first, to learn the tool names, then the rest.

The fault row fails: every run crashed.
This `ToolNode` has no error handling, so the tool's error ends the whole graph, and the agent gives no answer at all.
That is what this graph would do in production when the orders system fails.

## Fix the graph

Let the tool step turn any tool error into a message for the model:

```diff title="shop/graph.py"
-builder.add_node("tools", ToolNode(TOOLS))
+builder.add_node("tools", ToolNode(TOOLS, handle_tool_errors=True))
```

```bash
scrimmage test
```

```text title="Output"
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261107T195100Z-3f4a5b
test          row       fault                 runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                     3     -      3     3/3     100%  44-100%  1.0    0.00009  pass
order-status  fault 1   tool:get_order error  3     3      3     3/3     100%  44-100%  1.0    0.00009  pass
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0002 of a budget of $5
```

Now the model gets a tool message that starts with "Error", and it tells the user it could not look the order up.

A mock that names a tool the graph does not have stops the test after the first baseline run.

## Try next

[A LangGraph agent](../agents/langgraph.md) and [Limits](../limits.md).
