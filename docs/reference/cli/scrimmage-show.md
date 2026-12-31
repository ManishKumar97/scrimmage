# scrimmage show

Show one saved run, step by step.
It reads the files of an earlier [`scrimmage test`](scrimmage-test.md) and does not start your agent.

## Usage

```text
usage: scrimmage show [-h] [--dir DIR] test [run]
```

## Options

| Option | Description |
| --- | --- |
| `test` | The name of the test. |
| `run` | The number of the run. The default is the first that failed, or run 1. |
| `--dir` | The directory with the saved runs. The default is `scrimmage-runs`. The newest runs in it are used. |
| `-h`, `--help` | Show help. |

## Example

```text
$ scrimmage show payment-retry
FAIL payment-retry run 1
started   2026-12-31T00:15:02.367Z
duration  0.115s
trace     4bf92f3577b34da6a3ce929d0e0e4736
input     {"order_id": "1002"}

00:15:02.480Z  tools:charge_card(order_id='1002') raised TimeoutError: tools:charge_card timed out (fault, 0.001s)
00:15:02.482Z  tools:charge_card(order_id='1002') raised TimeoutError: tools:charge_card timed out (fault, 0.001s)

answer    Order 1002 is paid.
failure   tools:charge_card: expected 1 call, actual 2 calls
```

All times are in UTC.
