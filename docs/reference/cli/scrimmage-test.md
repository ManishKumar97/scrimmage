# scrimmage test

Run every test in `scrimmage.toml`.
Each test starts your agent in a new process.

## Usage

```text
usage: scrimmage test [-h] [--dir DIR] [--junit-xml FILE] [path]
```

## Options

| Option | Description |
| --- | --- |
| `path` | The test file. The default is `scrimmage.toml` in the current folder. |
| `--dir` | Save the runs in this directory. The default is `scrimmage-runs`, beside `scrimmage.toml`. |
| `--junit-xml` | Write the results to this file as JUnit XML, the format that CI systems read. |
| `-h`, `--help` | Show help. |

## Settings

```toml
[agent]
function        = "shop.agent:answer"
timeout_seconds = 60

[environment]
setup = "shop.fixtures:create_tables"

[[test]]
name       = "refund-order"
input      = "Refund order 1234."
runs       = 10
min_passes = 8
setup      = "shop.fixtures:one_open_order"

[[test.mock]]
tool    = "shop.tools:get_order"
args    = {order_id = "1234"}
returns = {status = "delivered"}

[[test.fault]]
tool = "shop.tools:refund"
do   = "timeout_after_execution"

[test.expect]
answer_contains = ["1234"]
verify          = "shop.checks:refunded_once"

[[test.expect.calls]]
tool  = "shop.tools:refund"
args  = {order_id = "1234"}
times = 1
```

Only `function` and `name` are required.

| Setting | Meaning |
| --- | --- |
| `function` | The function of your agent. |
| `timeout_seconds` | How long one run may take, with its `setup` and `verify`. The default is 300. |
| `setup` | Your own function. In `[environment]` it runs once, before the first test. In a `[[test]]` it runs before every run of that test. |
| `name` | The name of the test. |
| `input` | A text, or a table of keyword arguments. |
| `runs` | How often the test runs. The default is 1. |
| `min_passes` | How many runs must pass. The default is all of them. |
| `mock` | Returns `returns` in place of the real tool. With `args`, only for calls with these arguments. |
| `fault` | Makes a tool fail with `error`, `timeout` or `timeout_after_execution`. |
| `answer_contains` | Texts that must all be in the answer. |
| `verify` | Your own function. It gets the answer and must return `True`. |
| `calls` | Tools the agent must call, with optional `args`, `returns` and `times`. |

With `timeout_after_execution` the tool really runs and then times out, so use a test environment.

Each run starts a new process.
Files and databases keep the changes of earlier runs, so clean them in the `setup` of the test.

## Saved runs

Every run is saved in `scrimmage-runs`, beside `scrimmage.toml`.

```text
scrimmage-runs/2026-12-31T00-15-02.480Z/
    traces.jsonl
    1-refund-order-run-1.log
```

| File | What is in it |
| --- | --- |
| `traces.jsonl` | Every run as an [OpenTelemetry](https://opentelemetry.io) trace, with its input, answer, tool calls and calls to OpenAI models. |
| `*.log` | What the agent printed in one run, and the stack trace of a crash. |

Secrets from environment variables are replaced by their name, such as `<OPENAI_API_KEY>`.

Use [`scrimmage show`](scrimmage-show.md) to read a run.
Any tool that reads OpenTelemetry JSON can read `traces.jsonl`.
If your agent uses OpenTelemetry, its own spans are in the same trace.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Every test passed. |
| 1 | At least one test failed, or the agent crashed. |
| 2 | The file has a mistake or cannot be read, or the `setup` of `[environment]` failed. No test ran. |

## Example

```text
$ scrimmage test
PASS book-available-room
FAIL book-nonexistent-room
     tools:book_room(number=9): expected True, actual False
     checks:room_is_booked: expected True, actual False

1 passed, 1 failed
Details: scrimmage-runs/2026-12-31T00-15-02.480Z
```
