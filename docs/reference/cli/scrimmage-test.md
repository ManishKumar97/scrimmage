# scrimmage test

`scrimmage test` runs every test in a `scrimmage.toml`, with the faults you wrote, and prints how each row did.

## Usage

```text
usage: scrimmage test [-h] [--records DIR] [--json] [--compare EARLIER]
                      [--max-cost-usd USD]
                      [path]
```

## Description

It reads the test file and starts your agent once per run, as many times as the file's `runs` says.
It writes each run's record and a `result.json` into a records folder, and prints a table with one row per test row.
It makes the model calls your agent makes, so it spends money when your agent calls a real model, and never more than the budget in the file.
Before the first run it checks the file, as [`scrimmage check`](scrimmage-check.md) does.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |
| `--records DIR` | `scrimmage-runs/` beside the file | Write the records folder inside `DIR`. A new `DIR` is made with mode `0700` and a `.gitignore`. An existing `DIR` must be yours and no wider than `0700`. |
| `--json` | off | Print one JSON document in place of the table. See [JSON output](../../json-output.md). |
| `--compare EARLIER` | none | After the table, print how each row changed from an earlier records folder or its `result.json`. |
| `--max-cost-usd USD` | the file's `max_cost_usd` | Lower the cost cap to `USD` dollars, a number above 0. It never raises the cap. A file with `max_cost_usd = "none"` gets `USD`. |

## Arguments

| Argument | Default | Description |
|---|---|---|
| `path` | `scrimmage.toml` in the current folder | The test file. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Every row passed. |
| 1 | A row failed. |
| 2 | A mistake in the test, a failed baseline, a row with no result, a `--records` folder that cannot be used, or a test the budget stopped. |
| 3 | An infrastructure error, such as a model call that failed with nobody injecting it, a library version Scrimmage cannot gate, or a stop with Ctrl-C or SIGTERM, which still writes a `result.json` for the runs that had ended. |

The higher code wins: a failed row in a test with a mistake exits 2.

## Examples

The examples use a script agent that makes no model call, so each costs $0.
The file mocks one tool and times it out in the fault row, as in the [quickstart](../../quickstart.md).

### Run every test

```text
$ scrimmage test
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261204T002003Z-13b507
test          row       fault                   runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                       3     -      3     3/3     100%  44-100%  1.0    0.00000  pass
order-status  fault 1   tool:get_order timeout  3     3      3     3/3     100%  44-100%  1.0    0.00000  pass
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0000 of no budget
```

### Write the records somewhere else

```text
$ scrimmage test --records out
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/out/20261204T002059Z-639a6a
```

`out/` holds a `.gitignore` and the records folder.

### Print JSON

```text
$ scrimmage test --json
{
  "v": 1,
  ...
  "command": "test",
  "exit": 0,
  "status": "passed",
...
```

### See what changed since an earlier test

```text
$ scrimmage test --compare scrimmage-runs/20261204T001920Z-40bb70
...
compared with scrimmage-runs/20261204T001920Z-40bb70 (scrimmage 0.1.0): 2 rows
test          row                     before         after          change
order-status  baseline                3/3 0.44-1.00  3/3 0.44-1.00  unclear: these runs cannot tell the rates apart
order-status  tool:get_order timeout  3/3 0.44-1.00  3/3 0.44-1.00  unclear: these runs cannot tell the rates apart
```

### A row fails

```text
$ scrimmage test
...
fail: order-status baseline: 0/3 passed, pass_rate is 1
  3 runs: expect "delivered" not found: run-5f429ad692e0, run-a0744fbbe4db, run-3c70160a7fb5
```

The command exits 1.

## Files and network

It reads `scrimmage.toml`, your agent's code and the price file.
It writes `scrimmage-runs/<time>/` beside the file, or inside `--records DIR`, with one record and one `.log` per run, and a `result.json`.
It opens a local control server for the length of the command; your agent's own calls go where the agent sends them, after the gate has decided.
See [Security](../../security.md) for every connection.

## See also

- [scrimmage check](scrimmage-check.md) checks the file without running anything.
- [scrimmage show](scrimmage-show.md) reads a finished test.
- [Reading a finished test](../../show.md) explains the table and the comparison.
- [Judging an answer](../../judging.md) explains `expect` and `forbid`.
