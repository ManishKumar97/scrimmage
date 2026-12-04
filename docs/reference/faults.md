# Faults

A fault is the value of `do` in a `[[test.fault]]`.
This page lists every value, the calls it works on, and what the agent sees.
The keys of a fault are on [The fault table](config/fault.md).
A value on a call it does not work on is a mistake in the test, exit code 2, and the message names the fix.

## Every value of `do`

| Fault | Works on | What the agent sees |
|---|---|---|
| `timeout` | tool, MCP, model, web | A tool raises `TimeoutError`. A model call raises the library's `APITimeoutError`, after its retries. A web request raises its library's own timeout error, and an MCP tool an `MCPError` with code -32001, as if the other side never answered. |
| `error` | tool, MCP | A tool raises an error: `ToolException` under LangChain, `RuntimeError` in a hand-written loop, or the type named by `raises`. An MCP tool returns a failed result, as a real server does. |
| `empty` | tool, MCP, web | A gated tool returns the empty value of its declared return type, and never runs. An MCP tool returns a result with no content, and a web request gets a 200 with no body and no `Content-Type`. |
| `status N` | model, web | Any status from 400 to 599. A model call gets a real HTTP error reply and the library raises its own error. A web request gets a real reply with that status and a short plain-text body. |
| `refused` | model, web | A web request raises its HTTP library's `ConnectError`, and a model call raises the library's `APIConnectionError`. It is as if nothing listened on the server's port. |
| `reset` | model, web | A web request raises its HTTP library's `ReadError`, and a model call raises the library's `APIConnectionError`. It is as if the server dropped the connection. |
| `dns` | model, web | A web request raises its HTTP library's `ConnectError`, and a model call raises the library's `APIConnectionError`. It is as if the server's name did not resolve. |
| `bad body` | model, web | A complete 200 that says it is JSON, whose JSON does not parse. Reading it raises `json.JSONDecodeError`. |
| `context too long` | chat or Responses model call | The provider's reply to a prompt over the model's context. The library raises `BadRequestError`, or `APIError` at the stream's error event on a streamed Responses call. |
| `append` | tool, MCP, web | The call happens, and the fault's `text` is added at the end of what it returns. It does not work on a model call. |
| `replace` | tool, MCP, web, chat model call | The call happens, and what it returns is replaced by the fault's `text`, or only the `find` text in it is. A model call needs a `model`, and each choice's text of the reply is changed. |
| `slow Ns` | tool, MCP, web, chat model call | The call happens after N seconds, above 0 and at most 600, so a caller's own deadline can fire first. |
| `refuse` | chat model call with a `model` | A 200 whose answer is a refusal, in the form a real one takes for that request. Nothing is sent. |
| `unknown tool` | chat model call with a `model` | A 200 in which the model calls a tool the agent does not have. Nothing is sent. |
| `garble` | chat model call with a `model` | The call happens, and every fifth word of its reply becomes a stray token, as in a real incident. |
| `truncate` | chat model call with a `model` | The call happens, and its reply is cut short with `finish_reason` `length`. |
| `bad tool args` | chat model call with a `model` | The call happens, and the arguments of its tool calls do not parse as JSON. |

On a model call, `status 401` is the provider's own reply to a bad API key, so the library raises `AuthenticationError`.
`refused` is the library's own `ConnectError` on a web request, caused by a `ConnectionRefusedError`, as when nothing listens on the port.
`reset` is the library's own `ReadError`, caused by a `ConnectionResetError`, as when the server drops the connection.
`dns` is the library's own `ConnectError`, caused by a `socket.gaierror`, as when the name does not resolve.
`context too long` is the code `context_length_exceeded` on OpenAI and the type `invalid_request_error` on Anthropic.
`replace` on an Anthropic call changes the text of every `text` block of the reply, and `thinking` blocks and every other field stay as sent.
`slow 8s` makes the call happen after that many seconds, so a caller's own deadline can fire first, and on a model call gives the real reply eight seconds late, or the library's own timeout if the client's is shorter.
`refuse` on an Anthropic call is a plain decline with `stop_reason` `end_turn`, or with `form = "classifier"` a reply with `stop_reason` `refusal` and `stop_details`.
`unknown tool` needs a call that offers tools.
It is the tool the row names with `tool`, else one an earlier request of the same conversation offered that this one does not, else an offered tool's name with `_v2` added.
On OpenAI it is a tool call on Chat Completions or a `function_call` item on Responses, and on Anthropic a `tool_use` block with `stop_reason` `tool_use`.
`garble` on an Anthropic call garbles every `text` block, and `thinking` blocks stay as sent.
`truncate` on a reply of tool calls alone becomes the 400 OpenAI sends when the limit lands inside a tool call.
On an Anthropic call it cuts the first `text` block, drops the blocks after it, and sets `stop_reason` to `max_tokens`; a reply of tool calls alone keeps its first `tool_use` block with an empty `input`, as a real cut does.
`bad tool args` on an Anthropic call is a test mistake, because in a reply that is not streamed a tool call's input is a JSON object and cannot fail to parse.
The model faults `refuse`, `unknown tool`, `garble`, `truncate` and `bad tool args` need a `model`, and each is sent only on a chat call.

!!! warning "`refuse` and `refused` are two faults"
    `refuse` is a model's refusal: the call gets a 200 whose answer is a refusal.
    `refused` is a refused connection: a web request raises `ConnectError` and a model call raises `APIConnectionError`.
    One letter apart, they test different things.

On a tool, `refused`, `reset` and `dns` are not accepted.
Write `do = "error"` with `raises = "ConnectionRefusedError"`, `"ConnectionResetError"` or `"OSError"`.
`status N` is not accepted on a tool or an MCP tool either.
`error` is not accepted on a model call or a web request: use `status N`.
See [Changing a result](../changing-results.md) for `append`, `replace` and `slow`.

## A status on a model call

The openai library retries a 429, a 5xx and a connection error twice by itself.
The anthropic library raises the same class names for 400, 401, 429 and 500, and two more.

| Status | What the library raises |
|---|---|
| `429` | `RateLimitError`, after its retries. |
| `500` | `InternalServerError`, after its retries. |
| `400` | `BadRequestError`, at once. |
| `401` | `AuthenticationError`, at once: the provider's own reply to a bad API key, with the code `invalid_api_key` on OpenAI and the type `authentication_error` on Anthropic. |
| `413` | `ContentTooLargeError` in the anthropic library, at once. |
| `529` | `OverloadedError` in the anthropic library, after its retries. |

Any status from 400 to 599 works.
The table names the openai library's classes.
The anthropic library raises the same class names for 400, 401, 429 and 500.
Two statuses are particular to it: `status 529` and `status 413`.
The library does not retry a 413.

On a model call, `context too long` raises the library's `BadRequestError`, at once, or `APIError` at the stream's error event on a streamed Responses call.
On OpenAI it has the code `context_length_exceeded`, and a chat call and a Responses call each get their API's own reply.
On Anthropic it has the type `invalid_request_error` and a message that says the prompt is too long.
Each is the provider's own reply to a prompt over the model's context.
`timeout` raises the library's `APITimeoutError`, after its retries.
`refused`, `reset` and `dns` raise the library's `APIConnectionError`, after its retries.
`bad body` raises `json.JSONDecodeError`, at once: a complete 200 whose JSON does not parse.
`replace` with `text` and a `model`, and `slow 8s`, work on a chat call only.
`replace` gives the real reply with the text of each choice replaced by `text`, or each `find` in it.

An agent written with the anthropic library, such as [the example](../examples/anthropic-agent.md), runs on the `status 529` row.

`status 429` and `status 503` take `retry_after`.
See [Failing the model](../model-faults.md) for the retries, `context too long`, and the faults on a model's reply.

## The value `empty` gives a tool

The tool's declared return type gives the value.

| Declared | Value |
|---|---|
| `str` | `""` |
| a `list`, such as `list[dict]` | `[]` |
| a `dict` | `{}` |
| a `tuple` | `()` |
| a type that allows `None`, such as `str \| None`; `Any`, `object` or a type variable; or no annotation | `None` |

Under `empty` the tool's declared return type gives the value, as the table shows.
The container must be exactly `list`, `dict` or `tuple`; `Sequence`, `Mapping` and `set` are mistakes.
Any other type, such as a pydantic model, has no empty value, so `empty` on it is a test mistake.
The message names the fix: mock it with the fields of an empty result, or fault the web request inside the tool.
Only the return annotation is read.
A return annotation that cannot be resolved when the tool runs, such as a name imported only under `TYPE_CHECKING`, is a mistake too.

## What the faults do to a run

A fault fires on every call it names, unless `when` narrows it to the `first N` attempts, the Nth attempt alone with `call N`, or the first `requests N`; see [When it fires](config/fault.md#when-it-fires).
It fires only in the program Scrimmage started, not in its child processes, unless `children` is set; see [An agent run as a script](../scripts.md#faults-in-children).
If the agent never makes that call in a run, the run is not exercised: it was really a baseline run, so it is left out of the row's rate.
A row where the fault never fired tested nothing, and is reported as a test mistake.

## Faults by guide

- Failing the model: [Failing the model](../model-faults.md) covers `status N`, `context too long`, `slow Ns`, `replace` and the five faults in a model's reply.
- Web requests: [Web requests](../web-requests.md) covers the connection faults, `empty` and `bad body` on a web call.
- MCP tools: [MCP tools](../mcp.md) covers `timeout`, `error` and `empty` on an MCP tool.
- A changed result: [Changing a result](../changing-results.md) covers `append`, `replace` and `slow`.
