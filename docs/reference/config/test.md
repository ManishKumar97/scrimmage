# The [[test]] table

A `[[test]]` is one question for your agent and the rules that judge the answer.
A file has at least one.

## Keys

| Key | Type | Default | Description |
|---|---|---|---|
| `name` | text | required | The name of the test, unique in the file. |
| `question` | text | required | The question your agent gets. |
| `expect` | array of text or of arrays | required | What the answer must hold. Every item must match, and an item that is a list needs any one of its texts. |
| `forbid` | array of text | `[]` | What the answer must not hold. Any one match fails the run. |
| `pass_rate` | number | `1` | The share of judged runs that must pass, above 0 and up to 1. |
| `mock` | array of tables | none | The mocks of the test, written as [`[[test.mock]]`](mock.md). |
| `fault` | array of tables | none | The faults of the test, written as [`[[test.fault]]`](fault.md). |

A text in `expect` or `forbid` cannot be blank.
[Judging an answer](../../judging.md) explains how texts are compared.

## Example

```toml
[agent]
function = "acme.agent:answer"

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped", ["Oct 30", "October 30"]]
forbid   = ["delayed"]
```

The answer must hold `shipped` and one of the two dates.

## Rows and runs

Each test has a baseline row with no fault, and one more row for each `[[test.fault]]`.
Every row uses the test's mocks and runs `[agent] runs` times.
A row can pass only when more than half of its planned runs are judged.
See [Tests, rows and runs](../../concepts/tests.md#test-row-and-run).
