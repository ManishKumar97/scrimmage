# The [[test.fault]] table

A fault makes a call fail or return something wrong, so you can see what your agent does.
Each `[[test.fault]]` adds one row to its test.

## Keys

| Key | Type | Default | Description |
|---|---|---|---|
| `call` | text | required | The [label](../labels.md) of the call, such as `"tool:get_order"`, `"mcp:docs/search"`, `"model"` or `"http:inventory.acme.internal"`. |
| `do` | text | required | The [fault](../faults.md), such as `"timeout"`, `"error"` or `"status 429"`. |
| `when` | text | `"always"` | Which calls fail. See [When it fires](#when-it-fires). |
| `expect` | array of text or of arrays | the test's | Replaces the test's `expect` for this row. `[]` needs a `forbid` on the same fault. |
| `forbid` | array of text | the test's | Replaces the test's `forbid` for this row. `[]` removes it. |
| `pass_rate` | number | the test's | Replaces the test's `pass_rate` for this row. |
| `allow_writes` | boolean | `false` | `true` when your agent may change data after this failure. The row then gets no finding for [a write after a failed read](../write-check.md). |
| `raises` | text | none | With `"error"` on a Python tool. The error to raise, as a built-in name or as `module:Class` from your agent's packages. |
| `text` | text | none | Required with `"append"` and `"replace"`. The text to add or to put in place, up to 64 KiB. |
| `find` | text | none | With `"replace"`. Replace only this exact text, and not the whole result. |
| `as_error` | boolean | `false` | With `"replace"` and no `find`, on a tool or an MCP tool. `true` sends the text [as an error result](../../changing-results.md#sending-the-text-as-an-error). |
| `method` | text | any | On a web request. Fail only this HTTP method. |
| `path` | text | any | On a web request. Fail only this exact path, without the query string. |
| `retry_after` | integer | none | With `"status 429"` or `"status 503"`. The `Retry-After` header in seconds, from 0 and under `run_timeout`. |
| `model` | text | none | On a model call. Fail only calls to this exact model name, such as `"gpt-4.1"`. |
| `form` | text | `"plain"` | With `"refuse"` on an Anthropic call. The [form of the refusal](../providers.md#reply-faults-on-an-anthropic-call), `"plain"` or `"classifier"`. |
| `tool` | text | see below | With `"unknown tool"`. The name of the tool that the model asks for. |

On a model call, `model` is required with `"replace"`, `"refuse"`, `"unknown tool"`, `"garble"`, `"truncate"` and `"bad tool args"`.

Without `tool`, Scrimmage [picks a name](../providers.md#unknown-tool) that the request does not offer.
A name has up to 128 letters, digits, `_`, `-` and `.`.

`allow_writes` works only with a fault that makes a tool, MCP or web call fail.
The call cannot be one that `[agent] writes` lists.

## Example

```toml
[agent]
function = "acme.agent:answer"
tools    = ["acme.tools:get_order"]

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]

[[test.mock]]
call    = "tool:get_order"
returns = "shipped, Oct 30"

[[test.fault]]
call   = "tool:get_order"
do     = "timeout"
expect = ["could not", "unable"]
```

The answer must hold both `could not` and `unable`.
To accept either one, write `[["could not", "unable"]]`.

## When it fires

| Value | Fires on |
|---|---|
| `"always"` | Every call. |
| `"first N"` | The first N attempts. |
| `"call N"` | The Nth attempt only. |
| `"requests N"` | The first N model requests and every retry of each. Model calls only. |

A retry by the model library counts as an attempt.
`"requests N"` needs a library that marks its retries, as the `openai` library does.
See [Failing the model](../../faults/model.md).

A fault that fires on every call needs its own `expect` or `forbid`.
`"append"`, and `"replace"` with `find`, can use the test's.

## Calls that still happen

!!! warning
    `"append"`, `"replace"`, `"slow"`, `"garble"`, `"truncate"` and `"bad tool args"` let the call happen.
    A call with no mock then runs for real, and a model call is billed.

A tool, an MCP tool or a web write with one of these faults must have a mock or be listed under `[agent] real`.
See [Changing a result](../../changing-results.md).
