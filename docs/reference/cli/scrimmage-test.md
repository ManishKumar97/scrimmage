# scrimmage test

Run every test in `scrimmage.toml`.
Each test starts your agent in a new process.

## Usage

```text
usage: scrimmage test [-h] [path]
```

## Options

| Option | Description |
| --- | --- |
| `path` | The test file. The default is `scrimmage.toml` in the current folder. |
| `-h`, `--help` | Show help. |

## When a test passes

A test passes when the agent finishes without an error and everything in its `[test.expect]` table is true.

| Setting | What must be true |
| --- | --- |
| `answer_contains` | Each text is in the agent's answer, in any order. |
| `calls` | The agent called each tool, at least once or  `times`. |
| `verify` | Your own function returns `True`. It gets the agent's answer as its one argument, and runs after the agent with the real tools. |

## Tool faults

A `[[test.fault]]` table names a `tool` and what it must `do`.

| `do` | Does the tool run? | What the agent gets |
| --- | --- | --- |
| `error` | No | `RuntimeError` |
| `timeout` | No | `TimeoutError` |
| `timeout_after_execution` | **Yes** | `TimeoutError` |

Use `timeout_after_execution` to test whether your agent safely retries an operation that already succeeded.
The tool really runs so run in test environment.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Every test passed. |
| 1 | At least one test failed, or the agent crashed. |
| 2 | The file has a mistake or cannot be read. No test ran. |

## Example

```text
$ scrimmage test
PASS  book-available-room
FAIL  book-nonexistent-room
      tools:book_room(number=9): expected True, actual False
      checks:room_is_booked: expected True, actual False

1 passed, 1 failed
```
