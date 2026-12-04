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
| `--json` | off | Print one JSON document. See [JSON output](../json/commands.md#scrimmage-show-json). |

## Arguments

| Argument | Default | Description |
|---|---|---|
| `target` | the newest test under `scrimmage-runs/` in the current folder | A records folder or its `result.json`. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Something was shown. |
| 2 | No such folder or run, a bad run id, a folder with no run records, or a record or result of a version Scrimmage does not read. Also a file `show` refuses to open because it is a link, another user's, not a plain file or too large. |
| 3 | Scrimmage's own failure. |

## Examples

These examples read one records folder, `scrimmage-runs/20261204T025829Z-0f2a80`, written by the failing test on the [`scrimmage test`](scrimmage-test.md#examples) page.

### Show the newest test

```text
$ scrimmage show
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261204T025829Z-0f2a80
test          row       fault                   runs  fired  done  passed  rate  range  tools  cost     result
order-status  baseline  -                       3     -      3     0/3     0%    0-56%  1.0    0.00004  fail
order-status  fault 1   tool:get_order timeout  3     3      3     3/3     -     -      1.0    0.00004  baseline failed
range: a 95% Wilson interval, from these runs alone

run-00290a5694a1  order-status  baseline
outcome: answered; judged fail against the test's rules
 ms  call            gate  came back
  0  tool:get_order  real  shipped, Oct 30
385  model:openai    real  {"id": "chatcmpl-1", "object": "chat.completion", "created": 0, "model": "gpt...
answer: Your order shipped on Oct 30.
broken: expect "delivered" not found
suggestion (a heuristic): the baseline fails the test's rules. Fix it before reading the fault rows.

other runs, by row:
  order-status baseline: run-64fe630bb6eb, run-1d21b71be779
  order-status fault 1: run-c45bdbe52b50, run-fd5f92d3d5a6, run-264d7999e8ac
```

### Show one run

```text
$ scrimmage show --run run-00290a5694a1
run-00290a5694a1  order-status  baseline
outcome: answered; judged fail against the test's rules
 ms  call            gate  came back
  0  tool:get_order  real  shipped, Oct 30
385  model:openai    real  {"id": "chatcmpl-1", "object": "chat.completion", "created": 0, "model": "gpt...
answer: Your order shipped on Oct 30.
broken: expect "delivered" not found
suggestion (a heuristic): the baseline fails the test's rules. Fix it before reading the fault rows.
```

### Print JSON

```text
$ scrimmage show --json
{
  ...
  "command": "show",
  "exit": 0,
  "status": "shown",
  ...
  "result": {
    ...
    "command": "test",
    "exit": 1,
    "status": "failed",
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
