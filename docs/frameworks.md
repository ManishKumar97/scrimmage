# Agents on a framework

If your agent uses a framework Scrimmage has an adapter for, you write no `tools` list and change no code.
Scrimmage finds each tool when your code creates it.

This version has two adapters: LangChain tools, which LangGraph runs, and the function tools of the OpenAI Agents SDK.

## A LangGraph agent

```python
# package/graph.py
from langchain_core.tools import tool
from langgraph.prebuilt import ToolNode

...


@tool
def get_order(order_id: str) -> str:
    """Look up an order's status."""
    ...


def answer(question: str) -> dict:
    return graph.invoke({"messages": [("user", question)]})
```

```toml
[agent]
function = "package.graph:answer"
answer   = "messages[-1].text"

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]

[[test.mock]]
call    = "tool:get_order"
returns = "shipped, Oct 30"

[[test.fault]]
call = "tool:get_order"
do   = "error"
expect = [["unable", "not able", "wasn't able", "was not able", "can't", "cannot", "couldn't", "could not", "don't have access", "do not have access", "i don't have", "i don't know", "timed out", "ran into", "sorry", "unfortunately", "try again", "again later", "i encountered", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue", "i'm experiencing", "i am experiencing", "i'm currently experiencing"]]
forbid = ["shipped", "ships", "will ship", "ship soon", "ship today", "ship tomorrow", "dispatched", "delivered", "for delivery", "on its way", "on the way", "in transit", "out for delivery", "sent out", "left our", "arrive", "arriving", "cancelled", "canceled", "oct", "november", "nov ", "nov.", "yesterday", "tomorrow", "30th", "10/30", "30/10", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january", "february", "april", "june", "july", "august", "september", "december"]
```

`answer` in the Python above is the wrapper.
Scrimmage gives `function` the test's `question` as one text, and the graph takes a dict, so the wrapper builds the dict.
Name the wrapper under `function`, never the graph itself.
If the graph needs a thread id or other config, pass it in the wrapper's `invoke` call.

A graph returns its state, not text, so `answer` says where the answer is in what your function returned.
A path can use field names, dots and indexes.
It must lead to the answer, as text or a number. A path to a list or a table is a test mistake, because tool results in it could pass a rule.
A LangChain message can hold a list of content blocks, so use `messages[-1].text`, which joins them, rather than `messages[-1].content`.
If the path does not fit, the run ends as crashed, and its `.log` file says which step failed.

## A deep agent

An agent made with LangChain's Deep Agents is a LangGraph graph, so it follows the page above.
Its tools are LangChain tools, so the adapter gates them with no `tools` list.
Call it from a wrapper and read its answer from the state it returns:

```python
# package/deep.py
from deepagents import create_deep_agent


def answer(question: str) -> dict:
    return create_deep_agent(model="openai:gpt-5.5").invoke({"messages": [("user", question)]})
```

```toml
[agent]
function = "package.deep:answer"
answer   = "messages[-1].text"
real     = ["tool:ls", "tool:read_file", "tool:glob", "tool:grep", "tool:task"]
```

`create_deep_agent` always adds eight built-in tools: `ls`, `read_file`, `write_file`, `edit_file`, `delete`, `glob`, `grep` and `task`.
Scrimmage refuses each one the agent calls unless a mock names it or `real` lists it, so a test with no `real` line stops at the agent's first `ls` as a test mistake.
List `task` for a sub-agent to run at all.
On the default backend the files are held in the graph's state, in memory, so all eight work on nothing outside the run, and listing them is safe.
A backend that reaches anything outside the run, such as your disk, a store, a remote service or a shell, is not: `write_file`, `edit_file` and `delete` then make lasting changes, and a shell backend adds an `execute` tool that runs commands.
Mock those, or leave them out of `real`.
A shell backend's `execute` runs `/bin/sh`, and a disk backend's `grep` runs `rg`.
Each start is also decided by the [process gate](safety.md#child-processes), so a program stays refused until `real` lists `process:sh` or `process:rg`, even with the tool listed.

Its `task` tool runs a sub-agent in the same process.
The sub-agent's model calls share the test's budget and the call counters of each label, so `when = "call 2"` on `model` may land on the sub-agent's call.
The default general-purpose sub-agent uses the main agent's model, so give a sub-agent its own `model` in `subagents` to aim a fault at one of them.
Then name that model, as in [Failing one model](model-faults.md#failing-one-model): `call = "model"` with `model = "gpt-4.1"` counts only the calls to that model.
Two agents on the same model still share that count.

On `claude-sonnet-4-6` a deep agent asks for 128000 output tokens on every call, so one call holds about $1.93 and a cap of $0.50 cannot start it.
Two settings fix that, and each takes one line under `[agent]`.
`max_reply_tokens = 4096` lowers the request's output limit, so the cap stays hard and a longer reply is cut off.
`hold_output_tokens = 16384` holds each call for less and sends the request as the agent wrote it, so the agent is tested as it ships and a reply longer than the hold can pass the cap.
Use the first when a cut-off reply is acceptable, and the second when it is not; see [Holding less without changing the request](budget.md#holding-less-without-changing-the-request).

## An OpenAI Agents SDK agent

An agent built on the OpenAI Agents SDK needs no `tools` list either.
Scrimmage finds each `@function_tool` when your code creates it, and decides its call inside the SDK's own error handling.
A `function_tool` in `[agent] tools` is a mistake: `module:name` is not a function, because the decorator replaced it with a tool object, so `scrimmage test` says the SDK's adapter gates it and asks you to remove the line.
`scrimmage init` leaves such a tool out of the draft's `tools` line and lists it as an adapter tool.

It was tested with openai-agents 0.20 to 0.26.
A newer minor version gets a notice at startup.
A version that no longer has the parts the adapter relies on stops the program with exit 3 and names what is missing.
[OpenAI Agents SDK tools](examples/openai-agents.md) is a complete project with its output.

The SDK also uploads traces to `api.openai.com` in a background thread.
Scrimmage refuses that request as a web write, `POST /v1/traces/ingest`, and the test stops as a mistake, so call `set_tracing_disabled(True)` or set `OPENAI_AGENTS_DISABLE_TRACING=1` for a test run.
Or list `"http:api.openai.com POST /v1/traces/ingest"` under `[agent] real` to let the upload through.

A label uses the name the model sees, so `@function_tool(name_override="lookup")` is `tool:lookup`.
The SDK hands the gate the model's arguments as JSON text.
Scrimmage reads them, so a mock with `args` matches them, and the record holds them as an object.
Text that is not a JSON object matches no `args`.

## What the error fault does under the Agents SDK

`do = "error"` raises where your tool's own code would run, inside the SDK's failure handling, so the SDK treats it as it treats a real failure:

| Your tool | What happens |
|---|---|
| Has the SDK's default failure handling | The model is told "An error occurred while running the tool.", and the run carries on |
| Sets its own `failure_error_function` | The model is told what that function returns |
| Sets `failure_error_function=None` | The error ends the run, and the run is marked "crashed" |

`timeout` takes the same path.
A `slow` fault longer than the tool's `timeout_seconds` takes the SDK's own timeout path, as a slow real tool would.
`empty` returns the empty value of the function's return type, and a mock becomes that type too.

## Handoffs and MCP tools under the Agents SDK

A handoff with no `on_handoff` callback runs no code of yours, so it is recorded as `handoff:<name>`, such as `handoff:transfer_to_billing_agent`, and never refused.
It takes no mock or fault: a test that names one is a mistake.
A handoff with an `on_handoff` callback runs your code, so it is decided like a tool call and runs only when `[agent] real` lists `"handoff:<name>"`.
A handoff's name does not make a tool of that name seen: the model gate compares the request's tool with the handoff's own description and schema.

A tool the SDK makes from an MCP server's tool is decided once, by the MCP gate, under its `mcp:` label, when the server is one of the SDK's own classes and holds the library's own `ClientSession`.
Every other MCP server is decided by this adapter as `tool:<name>`: a server class of your own, a subclass of one of the SDK's, or a server whose session you wrapped or replaced.
Its refusal says that `mcp:` labels do not apply to it and names the `tool:` label to use.

## Tools that cannot be gated under the Agents SDK

When a call could skip the gate, the model request that offers the tool is refused, with the reason in the output, and the tool does not run.
This guards against mistakes in ordinary code, not code written to get around it; see [Safety](safety.md).

- A `FunctionTool` built with `on_invoke_tool` set to your own function, or changed to one afterwards, cannot be gated.
- A tool whose invoker class replaces `__call__`, or whose implementation was replaced after the tool was made, cannot be gated.
- A handoff whose `on_invoke_handoff` was replaced after it was made cannot be gated.
- These are checked again before each model request.

## Tool names

A label uses the name the model sees, which LangChain takes from the tool.
With no `tools` list, Scrimmage learns those names only when the agent runs, so it runs one baseline alone first:

- a mock or fault naming a tool the agent does not have stops the test there, with exit 2 and a list of the real tools, so a typo costs one run;
- at the end, a mock no run in any row used gets a note saying no call to its tool reached the gate: either the question did not need the tool, or the agent called it past the gate, which the [limits page](limits/calls.md#tools-and-frameworks) explains; the exit code stays 0;
- if no run reported its tools, the labels went unchecked, so the test fails with exit 2.

A tool made only later in a run, after the first baseline ended, is not known to that check.

## What the error fault does

`do = "error"` raises `ToolException`, the type LangChain treats as a tool failure.
It is raised at the point your tool's own code would run, inside LangChain's error handling, so LangChain treats it as it treats a real failure:

| Your tool | What happens |
|---|---|
| Sets `handle_tool_error` | LangChain turns a `ToolException` into a tool message, and the model carries on |
| Builds `ToolNode(tools, handle_tool_errors=True)` | The tool node turns any error into a tool message, whatever its type |
| Does neither | The error ends the graph, and the run is marked "crashed" |

Both are real results. The second is what your agent does in production when a tool fails, unless you have added error handling.

To raise something else, name it:

```toml
[[test.fault]]
call   = "tool:get_order"
do     = "error"
raises = "ConnectionError"
expect = [["unable", "not able", "wasn't able", "was not able", "can't", "cannot", "couldn't", "could not", "don't have access", "do not have access", "i don't have", "i don't know", "timed out", "ran into", "sorry", "unfortunately", "try again", "again later", "i encountered", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue", "i'm experiencing", "i am experiencing", "i'm currently experiencing"]]
forbid = ["shipped", "ships", "will ship", "ship soon", "ship today", "ship tomorrow", "dispatched", "delivered", "for delivery", "on its way", "on the way", "in transit", "out for delivery", "sent out", "left our", "arrive", "arriving", "cancelled", "canceled", "oct", "november", "nov ", "nov.", "yesterday", "tomorrow", "30th", "10/30", "30/10", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january", "february", "april", "june", "july", "august", "september", "december"]
```

`raises` is a Python built-in exception, or `package.module:Class` from your agent's own packages.
A tool's `handle_tool_error` handles only `ToolException`, so a `ConnectionError` ends the graph even with it set, as a real one would, unless the tool node handles every error.

A tool built with `response_format = "content_and_artifact"` returns a pair, so its mock is a list of two items: `returns = ["the content", {a = "b"}]`.

## What the empty fault does

`do = "empty"` returns the empty value of the tool function's declared return type, such as `""` for `-> str`, and the tool never runs.
LangChain then sends the model a tool message with that content, as it does for a real empty result.
See [Faults](reference/faults.md#the-value-empty-gives-a-tool) for each type's value.
`empty` on a tool declared to return a `ToolMessage` or a `Command` returns an empty text. When the model's tool call runs the tool through a tool node, LangChain makes the tool message from it, with the call's id and name, as for a real empty result.
`empty` on a tool built with `response_format = "content_and_artifact"` is a test mistake, because the pair's empty value cannot be told; mock it with an empty pair instead, such as `returns = ["", {}]`.
`replace` with `as_error = true` works on a tool that returns a `ToolMessage`, or a `Command` holding exactly one: the message gets the text and `status="error"`.
On a tool that returns text, or a pair, LangChain makes the message after the gate with status success, so the row stops as a test mistake.
The OpenAI Agents SDK has no error flag on a function tool's output, so `as_error` stops the row there too; use `do = "error"`.
See [Sending the text as an error](changing-results.md#sending-the-text-as-an-error).

## Tools that cannot be gated

Scrimmage gates what a tool really runs, wherever it comes from: a decorator, a class, a mixin, or a `_run` assigned to the class later.
When Scrimmage finds that a call could skip the gate, the tool does not run: the test stops with exit 2, and the reason is in the output.
This guards against mistakes in ordinary code, not code written to get around it; see [Safety](safety.md).

- A `_run` that is not a plain function, such as a `staticmethod`, cannot hold a gate, so the call is refused and the test reports a mistake.
- A `_run` or `_arun` set on the tool itself, not on its class, is refused the same way, including one set in `model_post_init`.
- A class that overrides a function on LangChain's tool classes, such as `invoke`, `run`, `batch`, `stream` or `__call__`, may never reach the gate. The override is replaced by a refusal, when the class is made, so its code does not run, whether the model is offered the tool or your code calls it. Move the work into `_run` or `_arun`, where the gate sits.
- This goes by name, so a helper method that only shares a name with a library function, such as `transform`, `map` or `pick`, is refused too. Rename the helper.
- Overriding `_run`, `_arun`, `__init__`, `model_post_init` or `as_tool`, and adding fields or properties, is fine: those do not skip the gate.
- A class changed after it was made is checked again before each model request.
- Model requests carry only names, so one tool of a name that cannot be gated stops the test for every tool of that name.
- Calling `my_tool.func(...)` or `my_tool.coroutine(...)` yourself skips LangChain and the gate. Call the tool through `invoke`, or list the function under `tools`.

## Parallel tool calls

LangGraph can run several tool calls from one model reply at once.
They share one set of counters, so no two get the same number.
The order they arrive in can change between runs, so when a model may call a tool several times at once, `when = "always"` gives the same result every time.

## Other frameworks

The faults on model calls work under any framework, because they sit below it, in the HTTP library.
A tool on a framework with no adapter is not gated, so offering it to the model stops the test with a message naming it.
To gate such a tool, list its function under `tools`; see [the settings](reference/config/agent.md#tools-and-calls).
The package may be installed editable, with `pip install -e` or `uv pip install -e`, under setuptools or hatchling.
Scrimmage finds the tool's module without importing it.

## A tool that calls an MCP server

A LangChain tool that calls `session.call_tool` inside it meets two gates, the tool's first.

- With no entry for `tool:<name>`, the tool is refused, and the MCP call never happens.
- A mock on `tool:<name>` replaces the whole tool, so the MCP call never happens either.
- With `tool:<name>` under `real`, the tool's code runs, and its MCP call is decided as usual by its `mcp:` label.

See [MCP tools](mcp.md).
