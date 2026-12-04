# The [[test]] table

Each `[[test]]` is one question for your agent, with the rules that judge the answer.
A file has at least one.
Scrimmage expands each test into rows: a baseline, then one row for each `[[test.fault]]`.

## Keys

| Key | Type | Default | Description |
|---|---|---|---|
| `name` | text | none | A name for the test, unique in the file. Required. |
| `question` | text | none | The question the agent gets. Required. |
| `expect` | array of text or of arrays | none | What the answer must hold: a list, every item must match, and an item is a text or a list of texts of which any one is enough. `["shipped", ["Oct 30", "October 30"]]`. |
| `forbid` | array of text | `[]` | A list of texts the answer must not hold. Optional. |
| `pass_rate` | number | 1 | The share of judged runs that must pass, above 0 and up to 1, such as `0.8`. Every judged run by default. |
| `mock` | array of tables | none | The test's mocks, written as `[[test.mock]]`. See [Mocks](mock.md). |
| `fault` | array of tables | none | The test's faults, written as `[[test.fault]]`. See [Faults](fault.md). |

For `expect`: Required.
For `expect`: See [Judging an answer](../../judging.md).
For `pass_rate`: More than half the planned runs must be judged for any result.

A rule text is never blank, as a blank text would be found in every answer.
`expect = ["shipped", ["Oct 30", "October 30"]]` needs the word `shipped` and one of the two dates.
By default every judged run must pass.
More than half the planned runs must be judged for any result.
See [Judging an answer](../../judging.md) for how the rules read an answer.

A fault can replace `expect`, `forbid` and `pass_rate` for its own row.
See [Faults](fault.md).

## An example

```toml
[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped", ["Oct 30", "October 30"]]
forbid   = ["delayed"]
```

## Rows and runs

A test has one baseline row with the test's mocks and no fault.
Each fault row has the same mocks and one fault, because faults are never combined.
Each row runs `[agent] runs` times.
See [Concepts](../../concepts.md#test-row-and-run).
