# scrimmage show

`scrimmage show` reads a finished test's records and says what happened.

## Usage

```text
usage: scrimmage show [-h] [--run RUN] [--compare EARLIER] [--json] [target]
```

## Description

It reads a records folder that `scrimmage test` wrote and prints the same table the test printed.
For each failing row it adds the timeline of the row's first failing run, the rules that run broke, and one suggestion, labelled a heuristic.
It makes no model call, writes nothing and opens no socket, so it costs $0.
It opens each file read-only, without following a link, and refuses a link, a file owned by another user or a file that is not a plain file.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |
| `--run RUN` | all failing rows | Show only this run, by its id, such as `run-3f9a1c40b2e1`. |
| `--compare EARLIER` | none | Compare the folder with an earlier records folder or its `result.json`, and run nothing. |
| `--json` | off | Print one JSON document. See [JSON output](../../json-output.md). |

## Arguments

| Argument | Default | Description |
|---|---|---|
| `target` | the newest test under `scrimmage-runs/` in the current folder | A records folder or its `result.json`. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Something was shown. |
| 2 | No such folder or run, a bad run id, or a file `show` refuses to open. |
| 3 | Scrimmage's own failure. |

## Examples

These examples read the records of a [`scrimmage test`](scrimmage-test.md) whose baseline row failed.

### Show the newest test

```text
$ scrimmage show
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261204T002003Z-13b507
test          row       fault                   runs  fired  done  passed  rate  range  tools  cost     result
order-status  baseline  -                       3     -      3     0/3     0%    0-56%  1.0    0.00000  fail
order-status  fault 1   tool:get_order timeout  3     3      3     3/3     -     -      1.0    0.00000  baseline failed
range: a 95% Wilson interval, from these runs alone

run-5f429ad692e0  order-status  baseline
outcome: answered; judged fail against the test's rules
ms  call            gate  came back
 0  tool:get_order  mock  shipped, Oct 30
answer: Order status: shipped, Oct 30
broken: expect "delivered" not found
suggestion (a heuristic): the baseline fails the test's rules. Fix it before reading the fault rows.

other runs, by row:
  order-status baseline: run-a0744fbbe4db, run-3c70160a7fb5
  order-status fault 1: run-b2d026629cdd, run-9fc8407f4b15, run-5408efff74fd
```

### Show one run

```text
$ scrimmage show --run run-40e0dee96448
run-40e0dee96448  order-status  fault 1: tool:get_order timeout
outcome: answered; judged pass against the test's rules
ms  call            gate   came back
 0  tool:get_order  fault  TimeoutError: get_order timed out (injected)
answer: I was unable to look that order up.
```

### Print JSON

```text
$ scrimmage show --json
{
  "v": 1,
  ...
  "command": "show",
  "exit": 0,
  "status": "shown",
...
```

### A folder that does not exist

```text
$ scrimmage show nosuch
scrimmage: nosuch: No such file or directory
$ echo $?
2
```

## Files and network

It reads `result.json` and the run records in the folder, and nothing else.
It writes nothing and makes no connection.
It leaves out values it knows are secrets, and the page on show says what can still be in the output; see [Reading a finished test](../../show.md).
See [Security](../../security.md) for every connection.

## See also

- [Reading a finished test](../../show.md) explains the table, the timeline and the suggestions.
- [scrimmage test](scrimmage-test.md) writes the folder `show` reads.
- [JSON output](../../json-output.md) lists every field of `--json`.
