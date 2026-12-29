# The [[test.mock]] table

A mock answers a call in place of the real one, so the real call does not run.
You can mock a tool, an MCP tool or a web request.
You cannot mock a model call.

## Keys of a tool or MCP mock

| Key | Type | Default | Description |
|---|---|---|---|
| `call` | text | required | The [label](../labels.md) of the call, such as `"tool:get_order"`, `"mcp:docs/search"` or `"http:inventory.acme.internal"`. |
| `returns` | any TOML value | none | The value to return. Required, unless a tool mock has `returns_from`. |
| `returns_from` | text | none | Tool mocks only. A function that builds the value, as `module:function`. |
| `type` | text | the tool's return type | Tool mocks only. The class to build from `returns`, as `module:Class`. |
| `args` | table | none | Answer only a call with exactly these arguments. Without it, the mock answers every call. |
| `recorded` | boolean | `false` | `true` marks a mock that [`scrimmage record`](../../recording.md) wrote. If no run uses it, the report gives a note and not a mistake. |

Dates and times are not allowed in `returns` or `args`.
Write a date in `returns` as text.

## Keys of a web mock

A web mock takes `call`, `recorded` and these keys.

| Key | Type | Default | Description |
|---|---|---|---|
| `method` | text | any | Answer only this HTTP method. |
| `path` | text | any | Answer only this exact path, without the query string. |
| `status` | integer | `200` | The status of the reply. |
| `headers` | table of text | none | Extra headers of the reply. |
| `json` | any TOML value | none | The body, as JSON. |
| `text` | text | none | The body, as text. Give `json` or `text`, not both. |

See [Web requests](../../web-requests.md).

## Example

```toml
[agent]
function = "acme.agent:answer"
tools    = ["acme.tools:get_order", "acme.tools:get_invoice"]

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]

[[test.mock]]
call    = "tool:get_order"
args    = {order_id = "1234"}
returns = {order_id = "1234", status = "shipped"}

[[test.mock]]
call         = "tool:get_invoice"
returns_from = "acme.mock_values:invoice_pdf"
```

## How a value is built

Scrimmage turns `returns` into the return type of the tool.

| The tool returns | What to write in `returns` |
|---|---|
| Text, a number, a list or a dict | The value. |
| A pydantic model or another class | A table of its fields. |
| An `Enum` | The value of the member. |
| `Stock \| None` | A table, to build a `Stock`. Any other value is kept as written. |
| Another union, such as `Stock \| Order` | The value. It is kept as written. |
| `bytes`, a `datetime` or a list of models | Use [`returns_from`](#mocks-built-by-a-function). |

A value that the class rejects is a test mistake.
The report warns when a value does not fit the return type of the tool.
Each call gets its own copy of the value.

## Mocks that match arguments

A mock with `args` answers only a call with the same arguments and the same types.
`{order_id = "1234"}` does not answer `get_order(1234)` or a call with an extra argument.

Mocks are tried in order, and the first match answers.
Put a mock with no `args` after the mocks with `args` on the same call.
Otherwise the mock with no `args` answers every call.

| Call | What to write in `args` |
|---|---|
| A Python tool | The parameter names and values, even for positional arguments. |
| A default that the call did not send | Leave it out. |
| A `**kwargs` parameter | A table under its name, such as `{kwargs = {a = 1}}`. |
| A LangChain tool called with positional arguments | `{args = [...]}` |

!!! warning
    A mock with no `args` answers every call, so it hides a wrong argument.
    Use `args` on a tool that changes data, such as a refund.

## Mocks that miss

A miss is a call that has mocks but matches none of them.

| The call | What happens |
|---|---|
| Listed by name under `[agent] real` | It runs for real. The report warns. |
| A web `GET` or `HEAD` | It runs for real. |
| Any other call | It is refused. |

`"tool:*"` under `real` does not cover a miss, because it includes tools that change data.

The report shows the arguments that differ from the nearest mock.
It removes known secret patterns, but a secret with no known pattern can still print.

To fix a miss, add a mock for the other value or remove `args`.
To refuse a miss, remove the tool from `real`.

A mock that no run used gives a note.
A web or MCP mock that you wrote by hand is a test mistake instead, unless its tool was called with other arguments.

## Mocks built by a function

Use `returns_from` for a value that TOML cannot hold, such as `bytes`.

```python
# acme/mock_values.py
def invoice_pdf() -> bytes:
    return b"%PDF-1.7 fixed test invoice"
```

The function takes no arguments and cannot be async.
It runs inside your agent's process, once for each mocked call.
Do not combine it with `returns` or `type`.

A `returns_from` function and a `type` class must be in one of your agent's own packages.
Those are the top-level packages named by `function`, `tools` and `evaluator`.
