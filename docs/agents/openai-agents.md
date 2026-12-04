# An OpenAI Agents SDK agent

An agent built on the OpenAI Agents SDK needs no `tools` list and no change to your code.
Scrimmage finds each `@function_tool` when your code creates it, and decides its call inside the SDK's own error handling.
[OpenAI Agents SDK tools](../examples/openai-agents.md) is a complete project with its output.

## Setting it up

A `function_tool` in `[agent] tools` is a mistake.
`module:name` is not a function, because the decorator replaced it with a tool object, so `scrimmage test` says the SDK's adapter gates it and asks you to remove the line.
`scrimmage init` leaves such a tool out of the draft's `tools` line and lists it as an adapter tool.

It was tested with openai-agents 0.20 to 0.26.
A newer minor version gets a notice at startup.
A version that lacks the parts the adapter relies on stops the program with exit 3 and names what is missing.

The SDK also uploads traces to `api.openai.com` in a background thread.
Scrimmage refuses that request as a web write, `POST /v1/traces/ingest`, and the test stops as a mistake, so call `set_tracing_disabled(True)` or set `OPENAI_AGENTS_DISABLE_TRACING=1` for a test run.
Or list `"http:api.openai.com POST /v1/traces/ingest"` under `[agent] real` to let the upload through.

## Tool names and arguments

A label uses the name the model sees, so `@function_tool(name_override="lookup")` is `tool:lookup`.
The SDK hands the gate the model's arguments as JSON text.
Scrimmage reads them, so a mock with `args` matches them, and the record holds them as an object.
Text that is not a JSON object matches no `args`.

## What the error fault does

`do = "error"` raises where your tool's own code would run, inside the SDK's failure handling, so the SDK treats it as it treats a real failure:

| Your tool | What happens |
|---|---|
| Has the SDK's default failure handling | The model is told "An error occurred while running the tool.", and the run carries on |
| Sets its own `failure_error_function` | The model is told what that function returns |
| Sets `failure_error_function=None` | The error ends the run, and the run is marked "crashed" |

`timeout` takes the same path.
A `slow` fault longer than the tool's `timeout_seconds` takes the SDK's own timeout path, as a slow real tool would.
`empty` returns the empty value of the function's return type, and a mock becomes that type too.
The SDK has no error flag on a function tool's output, so `replace` with `as_error` stops the row there; use `do = "error"`.
See [Sending the text as an error](../changing-results.md#sending-the-text-as-an-error).

## Handoffs

A handoff with no `on_handoff` callback runs no code of yours, so it is recorded as `handoff:<name>`, such as `handoff:transfer_to_billing_agent`, and never refused.
It takes no mock or fault: a test that names one is a mistake.
A handoff with an `on_handoff` callback runs your code, so it is decided like a tool call and runs only when `[agent] real` lists `"handoff:<name>"`.
A handoff's name does not make a tool of that name seen: the model gate compares the request's tool with the handoff's own description and schema.

## MCP tools

A tool the SDK makes from an MCP server's tool is decided once, by the MCP gate, under its `mcp:` label.
That holds when the server is one of the SDK's own classes and holds the library's own `ClientSession`.
Every other MCP server is decided by this adapter as `tool:<name>`: a server class of your own, a subclass of one of the SDK's, or a server whose session you wrapped or replaced.
Its refusal says that `mcp:` labels do not apply to it and names the `tool:` label to use.
See [MCP tools](../mcp.md).

## Tools that cannot be gated

When a call could skip the gate, the model request that offers the tool is refused, with the reason in the output, and the tool does not run.
The same guard applies as for [LangChain tools](langgraph.md#tools-that-cannot-be-gated), and these are the cases:

- A `FunctionTool` built with `on_invoke_tool` set to your own function, or changed to one afterwards, cannot be gated.
- A tool whose invoker class replaces `__call__`, or whose implementation was replaced after the tool was made, cannot be gated.
- A handoff whose `on_invoke_handoff` was replaced after it was made cannot be gated.
- These are checked again before each model request.
