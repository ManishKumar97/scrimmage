# scrimmage test

Run every test in `scrimmage.toml`.
Each test starts your agent in a new process.

## Usage

```text
usage: scrimmage test [-h] [path]
```

## Options

| Option | Description |
|---|---|
| `path` | The test file. The default is `scrimmage.toml` in the current folder. |
| `-h`, `--help` | Show help. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Every test finished. |
| 1 | The agent crashed in at least one test. |
| 2 | The file has a mistake or cannot be read. No test ran. |

## Example

```text
$ scrimmage test
order-status: finished, returned 'Order 1234 has shipped.'
refund: crashed, RuntimeError: no database
```
