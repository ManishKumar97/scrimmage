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
It makes the model calls your agent makes, so it spends money when your agent calls a real model.
It stops at the budget in the file, and one call can pass it; see [The budget](../../budget.md).
Before the first run it checks the file, as [`scrimmage check`](scrimmage-check.md) does.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |
| `--records DIR` | `scrimmage-runs/` beside the file | Write the records folder inside `DIR`. |
| `--json` | off | Print one JSON document in place of the table. See [JSON output](../json/result.md#scrimmage-test-json). |
| `--compare EARLIER` | none | After the table, print how each row changed from an earlier records folder or its `result.json`. |
| `--max-cost-usd USD` | the file's `max_cost_usd` | Lower the cost cap to `USD` dollars, a number above 0. It never raises the cap. A file with `max_cost_usd = "none"` gets `USD`. |

Use `--records` when the file's own folder cannot be written, such as a file mounted from a Kubernetes ConfigMap.
A relative `DIR` is relative to the folder you run the command in, not to the file.
A `DIR` that is missing is made with mode `0700` and a `.gitignore`; only `DIR` itself gets that mode.
A `DIR` that exists is used as it is, with no mode change and no `.gitignore`, and it must be yours, writable by you, and no wider than `0700`, or the exit is 2.
One you cannot write into, such as mode `0500`, is exit 2 as well; run `chmod 700` on it.
One owned by another user is exit 2 too, even when it is group-writable, as a volume's mount point is; point `--records` at `DIR/scrimmage-runs`.

## Arguments

| Argument | Default | Description |
|---|---|---|
| `path` | `scrimmage.toml` in the current folder | The test file. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Every row passed. |
| 1 | A row failed a rule. |
| 2 | A mistake in the test, a row with no result, a `--records` folder that cannot be used, or a test the budget stopped. Also when every baseline run ended without an answer, so the fault rows did not run. It wins over 1 when both apply. |
| 3 | An infrastructure error, such as a model call that failed with nobody injecting it, a library version Scrimmage cannot gate, or a stop with Ctrl-C or SIGTERM, which still writes a `result.json` for the runs that had ended. |

## Examples

The examples run one `scrimmage.toml` against an agent that calls a stand-in model server on `127.0.0.1`, so each costs $0.
Its test expects `delivered`, which the agent never says, so the baseline fails.

??? note "The scrimmage.toml"

    ```toml
    [agent]
    function     = "shop.agent:answer"
    tools        = ["shop.tools:get_order"]
    real         = ["tool:get_order"]
    writes       = []
    max_cost_usd = "none"
    model_hosts  = [{host = "127.0.0.1", provider = "openai"}]

    [[test]]
    name     = "order-status"
    question = "Where is order 1234?"
    expect   = ["delivered"]

    [[test.fault]]
    call   = "tool:get_order"
    do     = "timeout"
    expect = [["unable", "could not"]]
    forbid = ["shipped"]
    ```

### Run every test

```text
$ scrimmage test
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261204T025829Z-0f2a80
test          row       fault                   runs  fired  done  passed  rate  range  tools  cost     result
order-status  baseline  -                       3     -      3     0/3     0%    0-56%  1.0    0.00004  fail
order-status  fault 1   tool:get_order timeout  3     3      3     3/3     -     -      1.0    0.00004  baseline failed
range: a 95% Wilson interval, from these runs alone
fail: order-status baseline: 0/3 passed, pass_rate is 1
  3 runs: expect "delivered" not found: run-00290a5694a1, run-64fe630bb6eb, run-1d21b71be779
model calls cost $0.0001 of no budget
$ echo $?
1
```

### Write the records elsewhere and compare

```text
$ scrimmage test --records out --compare scrimmage-runs/20261204T025829Z-0f2a80
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/out/20261204T025846Z-39792a
...
compared with scrimmage-runs/20261204T025829Z-0f2a80 (scrimmage 0.1.0): 2 rows
test          row                     before         after          change
order-status  baseline                0/3 0.00-0.56  0/3 0.00-0.56  unclear: these runs cannot tell the rates apart
order-status  tool:get_order timeout  3/3 -          3/3 -          no result: a side has too few judged runs, or a baseline that failed, to compare
...
```

## Files and network

It reads `scrimmage.toml`, your agent's code and the price file.
It writes `scrimmage-runs/<time>/` beside the file, or inside `--records DIR`, with one record and one `.log` per run, and a `result.json`.
It opens a local control server for the length of the command; your agent's own calls go where the agent sends them, after the gate has decided.
See [Security](../../security.md) for every connection.

## See also

- [scrimmage check](scrimmage-check.md) checks the file without running anything.
- [scrimmage show](scrimmage-show.md) reads a finished test.
- [Judging an answer](../../judging.md) explains `expect` and `forbid`.
