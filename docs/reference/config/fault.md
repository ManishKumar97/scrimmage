# The [[test.fault]] table

A fault makes one call fail, or come back wrong, so you can see what your agent does.
Each `[[test.fault]]` adds one row to its test, and faults are never combined.
The [fault reference](../faults.md) lists every value of `do` and what the call gets.
The [label reference](../labels.md) lists every value of `call`.

## Keys

| Key | Type | Default | Description |
|---|---|---|---|
| `call` | text | required | The label of the call to fail, such as `"tool:get_order"`, `"mcp:docs/search"`, `"model"` or `"http:inventory.acme.internal"`. |
| `do` | text | required | The fault, such as `"timeout"`, `"error"` or `"status 429"`. Each value, and the calls it works on, is on [Faults](../faults.md). |
| `when` | text | `"always"` | When it fires: `"always"`, the default; `"first N"`, the first N attempts; `"call N"`, the Nth attempt alone; or on a model call `"requests N"`, the first N requests and every retry of each. |
| `raises` | text | none | For `"error"` on a Python tool: the error to raise, a built-in such as `"ConnectionError"`, or `package.module:Class` from your agent's packages. |
| `text` | text | none | With `"append"` and `"replace"`: the text to add, or to put in place. Up to 64 KiB. |
| `find` | text | none | With `"replace"`: replace only this text, wherever it is, compared exactly. Without it the whole result is replaced. |
| `as_error` | boolean | `false` | `true` on a whole `"replace"` (no `find`) of a tool or an MCP tool: the text is sent as an error result. See [Text and find](#text-and-find). |
| `retry_after` | integer | none | With `"status 429"` or `"status 503"` on a model call or a web request: the reply's `Retry-After` header, in whole seconds from 0. It must be under `run_timeout`. |
| `form` | text | `"plain"` | With `"refuse"` on a model call: `"plain"`, the default, or `"classifier"`. On an Anthropic call `"plain"` is a decline in the model's own words with `stop_reason` `end_turn`, and `"classifier"` is a refusal with `stop_reason` `refusal` and `stop_details`. |
| `tool` | text | see below | With `"unknown tool"` on a model call: the name of the tool the made-up call asks for, such as `"delete_account"`. Letters, digits, `_`, `-` and `.`, up to 128, as the MCP specification allows. |
| `model` | text | none | On a model call: fail only calls to this model, such as `"gpt-4.1"`. The whole name your code sends, compared exactly. |
| `method` | text | any | On a web request: fail only this method. |
| `path` | text | any | On a web request: fail only this exact path, with no query string. |
| `allow_writes` | boolean | `false` | `true` when writing after this fault's failed call is the right move, such as falling back to a fresh quote and saving it. The row then gets no finding for [a write after a failed read](../../judging.md#a-write-after-a-failed-read). |
| `expect` | array of text or of arrays | the test's | Replaces the test's for this row. `[]` is allowed only with a `forbid` that has a text in it, so the row is judged by `forbid` alone. |
| `forbid` | array of text | the test's | Replaces the test's for this row. `[]` drops the test's list. |
| `pass_rate` | number | the test's | Replaces the test's for this row. |

For `text`: Required with those two, refused with any other fault.
For `model`: Required with `"replace"` and the faults in a model's reply.

## Which calls take which fault

On a tool, an MCP tool or a web request, also `"append"` and `"replace"`, which change what a call returns, and `"slow 8s"`, which delays it by that many seconds; the call itself still happens.
See [Changing a result](../../changing-results.md).
On a chat model call, `"replace"` with a `model`, which changes the reply's text, and `"slow 8s"`; not `"append"`.
See [A guard model](../../faults/model-calls.md#a-guard-model).
On a chat model call with a `model`, the faults in a model's reply: `"refuse"`, `"unknown tool"`, `"garble"`, `"truncate"` and `"bad tool args"`; see [A reply that comes back wrong](../../reference/providers.md#a-reply-that-comes-back-wrong).
On a tool, write `"error"` with `raises` for the connection faults.

## When it fires

`"once"` and a bare number are refused: write `"first 1"` or `"call N"`.
`"requests N"` is for a model call only, and needs a library that marks its retries, as the openai library does.
See [Failing the model](../../faults/model.md) for why a model call usually needs `first 3`.

## Text and find

On a model call, it is looked for in the text of each choice of the reply.
`as_error` sends the text in the form the tool's framework uses for a real failure, so the agent's framework receives a failure result.
Whether the model sees the flag depends on the provider and the framework.
It works on a LangChain tool that returns a `ToolMessage`, or a `Command` holding exactly one, and on an MCP tool.
On any other call the row stops as a mistake and the text is not changed either.
`as_error` is refused when the fault is not `"replace"`, has a `find`, or is on a model call or a web request.
See [Sending the text as an error](../../changing-results.md#sending-the-text-as-an-error).

## Keys for a model call

For `retry_after`, see [A rate limit that says how long to wait](../../faults/model.md#a-rate-limit-that-says-how-long-to-wait).
On an OpenAI call any `form` is a test mistake.
See [Reply faults on an Anthropic call](../../reference/providers.md#reply-faults-on-an-anthropic-call).
Left out, `tool` is a tool the run offered in an earlier model request but does not offer in this one, or else the name of an offered tool with `_v2` added.
A name the request offers is a test mistake, as the call would then not be unknown.
See [`unknown tool`](../../reference/providers.md#unknown-tool).
See [Failing one model](../../faults/model-calls.md#failing-one-model) for `model`.

## Judging a fault row

`expect`, `forbid` and `pass_rate` replace the test's for this row.
A fault that fires on every call needs this or `forbid`, except `append` and `replace` with `find`, where the agent still gets the data; with `first N` or `call N` it can use the test's.
See [Judging an answer](../../judging.md).

## Writes after a fault

`allow_writes` is refused on a model call, on a fault that does not make the call fail (`"append"`, `"replace"` without `as_error`, `"empty"`, `"slow"`), and on a call that is itself in `writes`, where it would do nothing.
It is not sent to the agent.

## Example

```toml
[[test.fault]]
call   = "tool:get_order"
do     = "timeout"
expect = ["could not", "unable"]
```
