# The scrimmage.toml file

`scrimmage.toml` describes one agent and its tests.

## Layout

| Table | Description |
|---|---|
| [`[agent]`](agent.md) | What to run, what it may call for real, and what a test may spend. One per file. |
| [`[[test]]`](test.md) | A question and the rules that judge the answer. At least one. |
| [`[[test.mock]]`](mock.md) | A reply that a test gives in place of a real call. |
| [`[[test.fault]]`](fault.md) | A failure that a test injects into a call. |

An agent inside a web service also takes [the service keys](service.md).

A key or value that this version does not support stops the command with exit code 2.
The message names the table and the key.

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
```

Run [`scrimmage check`](../cli/scrimmage-check.md) to check the file.
[`scrimmage schema`](../cli/scrimmage-schema.md) prints its JSON Schema.

## Values from the environment

Write `${NAME}` in any text value to read it from the environment.

| In the file | Read as |
|---|---|
| `${TEST_TOKEN}` | The value of `TEST_TOKEN`. It can be empty, but a name that is not set stops the command with exit code 2. |
| `$${` | A literal `${`. |

A name holds letters, digits and `_`, and does not start with a digit.
Keys of the file are not filled in.

!!! note
    Scrimmage removes each filled-in value of 8 characters or more from records, summaries, reports and `result.json`.
    When the variable's name says it is a secret, such as `DB_PASSWORD`, it removes a value of 4 characters or more.

## See also

- [Placeholders](placeholders.md)
- [Faults](../faults.md)
- [Labels](../labels.md)
