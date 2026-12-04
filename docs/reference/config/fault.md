# The [[test.fault]] table

A fault makes one call fail, or come back wrong, so you can see what your agent does.
Each `[[test.fault]]` adds one row to its test, and faults are never combined.
The [fault reference](../faults.md) lists every value of `do` and what the call gets.
The [label reference](../labels.md) lists every value of `call`.

## Keys

| Key | Type | Default | Description |
|---|---|---|---|
| `call` | text | none | The label of the call to fail, such as `"tool:get_order"`, `"mcp:docs/search"`, `"model"` or `"http:inventory.acme.internal"`. Required. |
| `do` | text | none | The fault, such as `"timeout"` or `"status 429"`. Required, and its values are on the [fault reference](../faults.md). |
| `when` | text | `"always"` | When it fires: `"always"`, `"first N"`, `"call N"`, or on a model call `"requests N"`. |
| `raises` | text | none | With `"error"` on a Python tool: the error to raise, a built-in such as `"ConnectionError"`, or `package.module:Class` from your agent's packages. |
| `text` | text | none | With `"append"` and `"replace"`: the text to add, or to put in place, up to 64 KiB. Required with those two, refused with any other fault. |
| `find` | text | none | With `"replace"`: replace only this text, compared exactly. Without it the whole result is replaced. |
| `as_error` | boolean | `false` | `true` on a whole `"replace"` of a tool or an MCP tool: the text is sent as an error result, in the form the tool's framework uses for a real failure. |
| `retry_after` | integer | none | With `"status 429"` or `"status 503"` on a model call or a web request: the reply's `Retry-After` header, in whole seconds from 0. It must be under `run_timeout`. |
| `form` | text | `"plain"` | With `"refuse"` on a model call: `"plain"` or `"classifier"`. |
| `tool` | text | see below | With `"unknown tool"` on a model call: the name of the tool the made-up call asks for, such as `"delete_account"`. |
| `model` | text | none | On a model call: fail only calls to this model, such as `"gpt-4.1"`. Required with `"replace"` and the faults in a model's reply. |
| `method` | text | any | On a web request: fail only this method. |
| `path` | text | any | On a web request: fail only this exact path, with no query string. |
| `allow_writes` | boolean | `false` | `true` when writing after this fault's failed call is the right move. Not sent to the agent. |
| `expect` | array of text or of arrays | the test's | Replaces the test's `expect` for this row. |
| `forbid` | array of text | the test's | Replaces the test's `forbid` for this row. `[]` drops the test's list. |
| `pass_rate` | number | the test's | Replaces the test's `pass_rate` for this row. |

## When it fires

`"always"` fires on every call the fault names.
`"first N"` fires on the first N attempts.
`"call N"` fires on the Nth attempt alone.
`"requests N"` fires on the first N model requests and every retry of each.
`"once"` and a bare number are refused: write `"first 1"` or `"call N"`.
`"requests N"` is for a model call only, and needs a library that marks its retries, as the openai library does.
See [Failing the model](../../model-faults.md) for why a model call usually needs `first 3`.

## Text and find

`find` is looked for in the text of each choice of a model reply.
`as_error` is refused when the fault is not `"replace"`, has a `find`, or is on a model call or a web request.
It works on a LangChain tool that returns a `ToolMessage`, or a `Command` holding exactly one, and on an MCP tool.
On any other call the row stops as a mistake, and the text is not changed either.
Whether the model sees the flag depends on the provider and the framework.
See [Changing a result](../../changing-results.md) and [Sending the text as an error](../../changing-results.md#sending-the-text-as-an-error).

## Keys for a model call

For `retry_after`, see [A rate limit that says how long to wait](../../model-faults.md#a-rate-limit-that-says-how-long-to-wait).
`form` on an Anthropic call: `"plain"` is a decline in the model's own words with `stop_reason` `end_turn`, and `"classifier"` is a refusal with `stop_reason` `refusal` and `stop_details`.
On an OpenAI call any `form` is a test mistake.
See [Reply faults on an Anthropic call](../../model-faults.md#reply-faults-on-an-anthropic-call).
`tool` takes letters, digits, `_`, `-` and `.`, up to 128, as the MCP specification allows.
Left out, Scrimmage calls a tool the run offered in an earlier model request but does not offer in this one, or else the name of an offered tool with `_v2` added.
A name the request offers is a test mistake, as the call would then not be unknown.
See [`unknown tool`](../../model-faults.md#unknown-tool).
`model` is the whole name your code sends, compared exactly.
See [Failing one model](../../model-faults.md#failing-one-model).

## Judging a fault row

`expect`, `forbid` and `pass_rate` replace the test's for this row.
`expect = []` is allowed only with a `forbid` that has a text in it, so the row is judged by `forbid` alone.
A fault that fires on every call needs its own `expect` or `forbid`, except `"append"`, and `"replace"` with `find`, where the agent still gets the data.
With `first N` or `call N` it can use the test's.
See [Judging an answer](../../judging.md).

## Writes after a fault

`allow_writes` suits an agent that falls back to a fresh quote and saves it.
The row then gets no finding for [a write after a failed read](../../judging.md#a-write-after-a-failed-read).
It is refused on a model call, on a fault that does not make the call fail (`"append"`, `"replace"` without `as_error`, `"empty"`, `"slow"`), and on a call that is itself in `writes`, where it would do nothing.

## Example

```toml
[[test.fault]]
call   = "tool:get_order"
do     = "timeout"
expect = ["could not", "unable"]
```
