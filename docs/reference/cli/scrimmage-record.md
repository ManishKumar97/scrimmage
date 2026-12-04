# scrimmage record

`scrimmage record` runs each test's baseline and writes the real tool, MCP and web calls it saw as mocks, in a new file beside yours.

## Usage

```text
usage: scrimmage record [-h] [--json] [--test NAME] [--refresh LABEL]
                        [--runs N] [--max-cost-usd USD]
                        [path]
```

## Description

It runs each test's baseline with its mocks and nothing injected, once or `--runs N` times.
It writes each call that ran for real as a mock into `scrimmage.recorded.toml` beside your file, and never changes your file.
It makes the model calls your agent makes, so it spends money when your agent calls a real model, within the file's budget.
It makes the real calls you listed under `real`, so a recording of a write tool is a real write.
The mocks can hold customer data, so check them before you commit them.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |
| `--json` | off | Print one JSON document. See [JSON output](../../json-output.md). |
| `--test NAME` | every test | Record only this test. Repeat it to name more. |
| `--refresh LABEL` | none | Record this label again, though it already has a mock. Repeat it for more. |
| `--runs N` | `1` | Run each test's baseline `N` times, a whole number from 1 to 1000, and write one exact mock for each set of arguments the runs sent. The file's `runs` is not read. |
| `--max-cost-usd USD` | the file's `max_cost_usd` | Lower the cost cap to `USD` dollars, as for [`scrimmage test`](scrimmage-test.md). It never raises the cap. |

## Arguments

| Argument | Default | Description |
|---|---|---|
| `path` | `scrimmage.toml` in the current folder | The test file. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Every call that needs a mock got one, and every run answered. |
| 1 | The file is written, and a call is listed by hand, or a run did not answer. |
| 2 | A mistake: the file, `--runs`, a refused call, an unseen tool, the budget, or a file layout record cannot extend. A stop on the budget writes nothing. |
| 3 | An infrastructure error, including a bug in Scrimmage while it recorded. Nothing is written for a test whose record is incomplete. |

## Examples

The examples use a script agent that makes no model call, with `tool:get_order` listed under `real`, so each costs $0.

### Record one run

```text
$ scrimmage record
scrimmage record: 1 test, 1 run; records in /home/me/shop/scrimmage-runs/20261204T001946Z-ed1259
order-status  run-7ca3cb51f4b3  answered  wrote 1
wrote 1 mock to scrimmage.recorded.toml; scrimmage.toml is unchanged
recorded 1 of 1 calls that needed a mock
warning: the mocks hold replies from real systems, which can hold customer data; check them before you commit them
...
next: diff scrimmage.toml scrimmage.recorded.toml, then scrimmage test scrimmage.recorded.toml
```

### Read what it wrote

```diff
+# scrimmage record, 2026-12-04, run-7ca3cb51f4b3: tool:get_order with {"order_id": "1234"}, 1 call. It answers only these arguments.
+[[test.mock]]
+call     = "tool:get_order"
+recorded = true
+args     = {order_id = "1234"}
+returns  = "shipped, Oct 30"
```

### Record several runs

```text
$ scrimmage record --runs 3 --test order-status
scrimmage: --runs 3 with no max_cost_usd would call tool:get_order for real 3 times with no limit on model spend; set max_cost_usd in [agent], or record with --runs 1
scrimmage: nothing was recorded
```

Set `max_cost_usd` in the file, or pass `--max-cost-usd`, to record several runs.
The mocks then hold one exact entry for each set of arguments the runs sent.

## Files and network

It reads `scrimmage.toml`, your agent's code and the price file.
It writes `scrimmage.recorded.toml` beside the file, and a records folder in `scrimmage-runs/`.
It opens a local control server, and the calls you listed under `real` go where your agent sends them.
See [Security](../../security.md) for every connection.

## See also

- [Recording replies](../../recording.md) explains what is written and what is never written.
- [scrimmage test](scrimmage-test.md) runs the recorded file.
- [The budget](../../budget.md) explains `max_cost_usd`.
