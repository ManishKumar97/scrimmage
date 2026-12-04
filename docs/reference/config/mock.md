# The [[test.mock]] table

A mock answers a call in place of the real one, so the call never runs.
A test lists its mocks as `[[test.mock]]` tables.

## Keys of a tool or MCP mock

| Key | Type | Default | Description |
|---|---|---|---|
| `call` | text | required | The label of the call to mock, such as `"tool:get_order"`, `"mcp:docs/search"` or `"http:inventory.acme.internal"`. A model call cannot be mocked: it is real or a fault. |
| `returns` | any TOML value | none | The value to return, in TOML: text, a number, true or false, a list or a table. Required for an MCP tool, and for a tool with no `returns_from`. |
| `returns_from` | text | none | On a Python tool: a function of no arguments that builds the value, as `module:function`, for a value TOML cannot hold, such as `bytes`. It is called on every mocked call. |
| `type` | text | the return annotation | On a Python tool: the type to build the value into, as `module:Class`. Optional; read from the tool's return annotation when left out. |
| `args` | table | none | On a tool or MCP mock: the arguments it answers, exactly, as a table, such as `{order_id = "1234"}`. See [Mocks that match arguments](mock.md#mocks-that-match-arguments). |
| `recorded` | boolean | `false` | `true` marks a mock written from a recorded run, not by hand. Its only effect: if no run used it, the report gives a note, not a test mistake. |

For `returns`: Dates and times are not allowed; write them as text.
For `returns_from`: Give `returns` or `returns_from`, not both, and no `type` beside it.
For `returns_from`: See [Mocks built by a function](mock.md#mocks-built-by-a-function).
For `type`: See [How a value is built](#how-a-value-is-built).
For `type`: Only the return annotation is read, so a parameter type imported only under `TYPE_CHECKING` does not matter.
For `type`: A return annotation that cannot be resolved when the tool runs is not checked, and the value is kept as written; a table then gets a note that says to name its class here.
For `type`: The report warns, once per test and mock, when the value does not fit the tool's return annotation: a table for `-> str`, table items for `-> list[Order]`, a `type` that is not the annotation's class or a subclass of it, or a `returns_from` value of another class.
For `type`: The warning names the fix, and the exit code stays as it is, because the annotation can be the wrong one.
For `type`: An `int` fits `float`, a `bool` fits `int`, a `bytearray` fits `bytes`, a list fits `tuple`, and a `TypedDict` is read as `dict`.
For `type`: `Any`, `object`, `-> None`, which TOML cannot write, a `TypeVar`, a `Literal`, a `NewType`, a `Protocol`, and an iterator or generator, which a list stands in for, are not checked.
For `args`: A web mock has no `args`.

An MCP mock takes `call`, `returns`, `args` and `recorded` only.
See [MCP tools](../../mcp.md).
`scrimmage record` writes `recorded = true`; see [Recording replies](../../recording.md).

## Keys of a web mock

A web mock has the label `http:<host>`, such as `"http:inventory.acme.internal"`, in `call`, and takes `recorded` as a tool mock does.
See [Web requests](../../web-requests.md).

| Key | Type | Default | Description |
|---|---|---|---|
| `method` | text | any | On a web request: match only this method. |
| `path` | text | any | On a web request: match only this exact path, with no query string. |
| `status` | integer | 200 | On a web request: the status of the reply. 200 by default. |
| `headers` | table of text | empty | On a web request: extra reply headers, as a table of text. |
| `json` | any TOML value | none | On a web request: the body, as JSON. |
| `text` | text | none | On a web request: the body, as text. |

## How a value is built

A mock's `returns` is written in TOML.
If the tool returns its own type, Scrimmage builds that type from the mock:

- the type is read from the tool's return annotation, such as `-> Stock`, or from the mock's `type`;
- `-> Stock | None` and `-> Optional[Stock]` build a `Stock` from a table, as TOML cannot write `None`, and keep any other value as written, so `-> Path | None` with `"/tmp"` gives the text, and `-> Status | None` builds the member a value names and keeps any other value as written;
- a pydantic model is built with `model_validate`, an `Enum` from its value, `Status("shipped")`, and any other class with `Type(**returns)`;
- a mock that does not fit the type is a test mistake, and an `Enum` value that is no member names the first 10 members.
  When the class rejects a table, the mistake names a missing or unknown key, a pydantic model's failing fields and their error types, or the error's class.
  It never quotes the error's message, which can quote a value.

A `Flag` takes any valid combination of its members, such as `3` for `READ | WRITE`; the mistake for a value that is no combination lists only the single members.

Any other union, such as `-> Stock | Order`, keeps the value as written.
Each call gets its own copy of the value, so a change the agent makes to it is not seen by the next call.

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

`scrimmage record` writes these for you, with `recorded = true`; see [Recording replies](../../recording.md).
You can write `args` by hand too.
It is the way to pin a tool that writes: a mock of `refund_order` with `args = {order_id = "1234"}` answers a refund of order 1234 and refuses a refund of order 5678, which never runs.
A mock with no `args` answers every call to its tool, so on a tool that writes it hides every difference between calls.

What `args` must hold is the form the gate sees:

| Call | The arguments as `args` holds them |
|---|---|
| A plain or method tool | Bound by the signature, so the names are the parameters' names, whether the call was positional or not. |
| A `**kwargs` parameter | Nested under its own name: `{kwargs = {a = 1}}`. |
| A default the call did not send | Absent. Defaults are not filled in. |
| A LangChain tool called positionally | `{args = [...]}`. |
| An argument a framework fills in and never shows the model | Not held, so not compared. |

Each value must be text, a number, `true` or `false`, a list or a table.
A TOML date, time or datetime is a mistake, exit code 2, because the gate can never hold one and the mock could never match.

A call that had a mock on its label and matched none is a miss.
The report says so, with the arguments the call sent and the mock that came nearest; see [Mocks that miss](#mocks-that-miss).

A mock with no `args` above a mock with `args` on the same label is a mistake, exit code 2: the first answers every call, so the second never does.
Put the mock with `args` first and the catch-all last.

`real = ["tool:*"]` does not cover a call that misses a mock with `args`.
Such a call is refused unless its label is under `real` by name, such as `"tool:get_order"`, because `tool:*` includes tools that write.
`scrimmage record` on a file with these mocks follows the same rule.

An unused hand-written tool mock is a note, whether or not `[agent] tools` is set.
Its label was checked against the tools list, or, in a plain run with no tools list, against the tools the agent reported when its process ended, so it cannot be a typo.
A service run with no tools list has neither, because a service process does not end between runs, so the test ends with the mistake "no run reported the agent's tools".
Whether the model calls a tool changes from run to run, so the test does not fail on it.
An unused mock with `args` is a note when its tool was called with other arguments.
An unused recorded mock is a note too, because a later run that does not repeat a recorded call leaves it unused by design.
An unused hand-written web or MCP mock is still a mistake, as its label may be misspelled.

## Mocks that miss

A miss on a tool under `real` by name is a warning, and the exit code does not change: the team said the call is safe, and the result is a real observation of the agent.
A miss on a tool that is not under `real` by name is a refusal, and it names the arguments.
A web read that misses runs for real, and a web write that misses is refused.

```text
warning: tool:get_stock with {"sku": "SKU-42"} matched no mock and ran for real, as it is under [agent] real; nearest mock (heuristic: fewest differing arguments): {"sku": "42"}, differs at sku; values cleaned by a heuristic (order-status baseline, 1 of 1 runs)
```

The warning shows values only for the arguments that differ.
Every other argument shows its name and type, such as `<str>`.
The nearest mock is a guess, chosen for display only: it never decides a match.
Values are cleaned by a heuristic, so a secret that fits no pattern and sits under an ordinary key name may still print.
The same misses are in `--json`, in `mock_misses`; see [JSON output](../json/result.md#scrimmage-test-json).
A row that had a miss says so beside its broken rules, and `mock_miss_count` is on every row and run.

To act on a miss:

| You want | Do |
|---|---|
| The flip gone at its source | Fix the tool description or the prompt, so the model sends one form. |
| Both values answered | Add a second mock for the other value. |
| One reply for any value | Remove `args`. |
| A miss to stop the run | Remove the tool from `real`. |

## Mocks built by a function

TOML has no bytes, and no form for a `datetime`, a list of models or a class that is not built from a table.
A tool that returns one can still be mocked: name a function that builds the value with `returns_from`.

```toml
[[test.mock]]
call         = "tool:get_invoice"
returns_from = "acme.mock_values:invoice_pdf"
```

```python
# acme/mock_values.py
def invoice_pdf() -> bytes:
    return b"%PDF-1.7 fixed test invoice"
```

The function takes no arguments.
It is called on every mocked call, so a change the agent makes to one value is not seen by the next call.
Its value goes to the agent as it is: nothing is built from it, and `type` is refused beside it.
To give a different value per argument set, add `args` and one mock for each set.

The function must be in one of your agent's own packages, the ones that `function` and `tools` name.
One outside them is a mistake, exit code 2, before the first run.
It runs inside your agent's process, as a `type`'s class does; see [Security](../../security.md#the-plan-is-data).

These are mistakes in the test, exit code 2:

- `returns_from` with `returns` or `type`;
- `returns_from` on an MCP or web mock, whose reply is JSON or text that `returns`, `json` or `text` already holds;
- an `async` function, or one that returns an awaitable;
- a function that raises.
  The line names the function and its error's class, never the error's message, which can quote a value.
