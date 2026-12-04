# Faults

A fault is the value of `do` in a `[[test.fault]]`.
This page lists every value, the calls it works on, and what the agent sees.
The keys of a fault are on [The fault table](config/fault.md).
A value on a call it does not work on is a mistake in the test, exit code 2, and the message names the fix.

## Every value of `do`

| Fault | Works on | What the agent sees |
|---|---|---|
| `timeout` | tool, MCP, model, web | A tool raises `TimeoutError`. A model call, a web request or an MCP tool raises the library's own timeout error, as if the other side never answered. |
| `error` | tool, MCP | A tool raises an error: `ToolException` under LangChain, `RuntimeError` in a hand-written loop, or the type named by `raises`. An MCP tool returns a failed result, as a real server does. |
| `empty` | tool, MCP, web | A tool returns the empty value of its declared return type, and never runs. An MCP tool returns a result with no content, and a web request gets a 200 with no body and no `Content-Type`. |
| `status N` | model, web | Any status from 400 to 599. A model call gets a real HTTP error reply and the library raises its own error; a web request gets a reply with that status and a short plain-text body. |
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
| `401` | `AuthenticationError`, at once: the provider's own reply to a bad API key. |
| `413` | `ContentTooLargeError` in the anthropic library, at once. |
| `529` | `OverloadedError` in the anthropic library, after its retries. |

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

The container must be exactly `list`, `dict` or `tuple`; `Sequence`, `Mapping` and `set` are mistakes.
Any other type, such as a pydantic model, has no empty value, so `empty` on it is a test mistake.
The message names the fix: mock it with the fields of an empty result, or fault the web request inside the tool.
Only the return annotation is read.
A return annotation that cannot be resolved when the tool runs, such as a name imported only under `TYPE_CHECKING`, is a mistake too.

## What the faults do to a run

A fault fires on every call it names, unless `when` narrows it; see [When it fires](config/fault.md#when-it-fires).
It fires only in the program Scrimmage started, not in its child processes, unless `children` is set; see [An agent run as a script](../scripts.md#faults-in-children).
If the agent never makes that call in a run, the run is not exercised: it was really a baseline run, so it is left out of the row's rate.
A row where the fault never fired tested nothing, and is reported as a test mistake.

## Faults by guide

- Failing the model: [Failing the model](../model-faults.md) covers `status N`, `context too long`, `slow Ns`, `replace` and the five faults in a model's reply.
- Web requests: [Web requests](../web-requests.md) covers the connection faults, `empty` and `bad body` on a web call.
- MCP tools: [MCP tools](../mcp.md) covers `timeout`, `error` and `empty` on an MCP tool.
- A changed result: [Changing a result](../changing-results.md) covers `append`, `replace` and `slow`.
