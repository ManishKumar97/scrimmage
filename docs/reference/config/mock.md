# The [[test.mock]] table

A mock answers a call in place of the real one, so the call never runs.
A test lists its mocks as `[[test.mock]]` tables.
A model call cannot be mocked: it is real or a fault.

## Keys of a tool or MCP mock

| Key | Type | Default | Description |
|---|---|---|---|
| `call` | text | none | The label of the call to mock, such as `"tool:get_order"` or `"mcp:docs/search"`. Required. |
| `returns` | any TOML value | none | The value to return: text, a number, true or false, a list or a table. Required for an MCP tool, and for a tool with no `returns_from`. |
| `returns_from` | text | none | On a Python tool: a function of no arguments that builds the value, as `module:function`. Not with `returns` or `type`. |
| `type` | text | the return annotation | On a Python tool: the type to build the value into, as `module:Class`. |
| `args` | table | none | The arguments the mock answers, exactly, such as `{order_id = "1234"}`. A web mock has no `args`. |
| `recorded` | boolean | `false` | `true` marks a mock written from a recorded run, not by hand. |

`returns` cannot hold a date or a time: write it as text.
An MCP mock takes `call`, `returns`, `args` and `recorded` only.
See [MCP tools](../../mcp.md).
`recorded` has one effect: if no run used the mock, the report gives a note, not a test mistake.
`scrimmage record` writes `recorded = true`; see [Recording replies](../../recording.md).

### Building the value

An annotation of one class or `None`, such as `-> Stock | None`, builds the class from a table.
Any other value is kept as written, except that an `Enum` member's value builds that member, so `returns = "shipped"` builds `Status("shipped")`.
Only the return annotation is read, so a parameter type imported only under `TYPE_CHECKING` does not matter.
A return annotation that cannot be resolved when the tool runs is not checked, and a table then gets a note that says to name its class in `type`.
The report warns, once per test and mock, when the value does not fit the annotation, and the exit code stays as it is.
An `int` fits `float`, a `bool` fits `int`, a `bytearray` fits `bytes`, a list fits `tuple`, and a `TypedDict` is read as `dict`.
`Any`, `object`, `-> None`, a `TypeVar`, a `Literal`, a `NewType`, a `Protocol`, and an iterator or generator are not checked.

### Mocks built by a function

TOML has no bytes, and no form for a `datetime` or a class that is not built from a table.
Name a function that builds the value with `returns_from`:

```toml
[[test.mock]]
call         = "tool:get_invoice"
returns_from = "acme.mock_values:invoice_pdf"
```

The function takes no arguments, and is called on every mocked call, so a change the agent makes to one value is not seen by the next call.
Its value goes to the agent as it is.
It must be in one of your agent's own packages, the ones `function` and `tools` name, and it runs inside your agent's process; see [Security](../../security.md#the-plan-is-data).
These are mistakes in the test, exit code 2: `returns_from` with `returns` or `type`, on an MCP or web mock, an `async` function, or a function that raises.
For a function that raises, the line names the function and its error's class, never the message.

## Keys of a web mock

A web mock has the label `http:<host>`.
See [Web requests](../../web-requests.md).

| Key | Type | Default | Description |
|---|---|---|---|
| `method` | text | any | Match only this method. |
| `path` | text | any | Match only this exact path, with no query string. |
| `status` | integer | 200 | The status of the reply, 100 to 599. |
| `headers` | table of text | empty | Extra reply headers. `Content-Length`, `Content-Encoding` and `Transfer-Encoding` cannot be set. |
| `json` | any TOML value | none | The body, as JSON. Not with `text`. |
| `text` | text | none | The body, as text. Not with `json`. |

## Mocks that match arguments

A tool or MCP mock with `args` answers only a call whose arguments equal its `args` exactly.
The types must match too: `{order_id = "1234"}` answers `get_order("1234")`, not `get_order(1234)`, `get_order("5678")` or a call that also sends another argument.
There is no looser form: no subset, no ignored key and no pattern.
A call that does not match goes on to the next mock, and the first mock that matches wins.
Then it goes to the normal rule: it runs for real if its label is under `real`, and is refused if it is not.
So a mock never gives one order's data to a question about another.

```toml
[[test.mock]]
call    = "tool:get_order"
args    = {order_id = "1234"}
returns = {order_id = "1234", status = "shipped", delivered = "Oct 30"}
```

`args` pins a tool that writes: a mock of `refund_order` with `args = {order_id = "1234"}` answers a refund of order 1234 and refuses a refund of order 5678.
A mock with no `args` answers every call to its tool, so on a tool that writes it hides every difference between calls.
A mock with no `args` above a mock with `args` on the same label is a mistake, exit code 2, because the first answers every call.
Put the mock with `args` first and the catch-all last.

| Call | The arguments as `args` holds them |
|---|---|
| A plain or method tool | Bound by the signature, so the names are the parameters' names, whether the call was positional or not. |
| A `**kwargs` parameter | Nested under its own name: `{kwargs = {a = 1}}`. |
| A default the call did not send | Absent. Defaults are not filled in. |
| A LangChain tool called positionally | `{args = [...]}`. |
| An argument a framework fills in and never shows the model | Not held, so not compared. |

Each value must be text, a number, `true` or `false`, a list or a table.
A TOML date, time or datetime is a mistake, exit code 2, because the gate can never hold one and the mock could never match.

`real = ["tool:*"]` does not cover a call that misses a mock with `args`.
Such a call is refused unless its label is under `real` by name, such as `"tool:get_order"`, because `tool:*` includes tools that write.

An unused hand-written tool mock is a note.
An unused mock with `args` is a note when its tool was called with other arguments.
An unused recorded mock is a note too, because a later run that does not repeat a recorded call leaves it unused by design.
An unused hand-written web or MCP mock is still a mistake, as its label may be misspelled.

## Mocks that miss

A call that had a mock on its label and matched none is a miss.
A miss on a tool under `real` by name is a warning, and the exit code does not change.
A miss on a tool that is not under `real` by name is a refusal, and it names the arguments.
A web read that misses runs for real, and a web write that misses is refused.

```text
warning: tool:get_stock with {"sku": "SKU-42"} matched no mock and ran for real, as it is under [agent] real; nearest mock (heuristic: fewest differing arguments): {"sku": "42"}, differs at sku; values cleaned by a heuristic (order-status baseline, 1 of 1 runs)
```

The warning shows values only for the arguments that differ.
The nearest mock is a guess, chosen for display only: it never decides a match.
Values are cleaned by a heuristic, so a secret that fits no pattern and sits under an ordinary key name may still print.
The same misses are in `--json`, in `mock_misses`; see [JSON output](../json/result.md).
A row that had a miss says so beside its broken rules, and `mock_miss_count` is on every row and run.

| You want | Do |
|---|---|
| The flip gone at its source | Fix the tool description or the prompt, so the model sends one form. |
| Both values answered | Add a second mock for the other value. |
| One reply for any value | Remove `args`. |
| A miss to stop the run | Remove the tool from `real`. |
