# JSON output: the result

`scrimmage test --json`, `check`, `record`, `init` and `show` with `--json` print one JSON document on standard output and nothing else.
They are for a coding agent or a CI step that reads the result, not the table.
Read the document with one `json.loads` of standard output, then act on its fields and their stable values, never on message text.
The document is printed when the command ends, and a test can take minutes, so nothing is printed before then.
This page covers the envelope, `test` and `--compare`.
[Records and the other documents](records.md) covers `check`, `record`, `init`, `show` and the record lines.

Its shape is the JSON Schema `scrimmage/schemas/cli.v1.json`, which ships in the package.
The schema is open: a field it does not list, and a value it does not list for a field that lists its values, both fit, so any version 1 copy of it reads any version 1 document.

## The envelope

Every command's document starts with the same fields:

```json
{
  "v": 1, "scrimmage": "0.1.0",
  "build": {"commit": "5bc2ce00c89d46bf3f7d7778d30c923093af52a7", "dirty": false, "from": "stamp"},
  "command": "test", "exit": 1, "status": "failed", "config": "scrimmage.toml",
  "mistakes": [{"message": "order-status fault 1: the fault never fired in any run, so the row tested nothing"}],
  "notes": [], "warnings": [], "infra": []
}
```

| Field | Meaning |
|---|---|
| `v` | The version of this format, 1. |
| `scrimmage` | The installed Scrimmage version. `unknown` when Scrimmage runs with no package metadata, such as from a source tree. |
| `build` | The build that wrote the document, below. |
| `command` | `test`, `check`, `record`, `init` or `show`. |
| `exit` | The process's exit code. Always equal to it. |
| `status` | A word for the exit code, per command, below. |
| `config` | The file read, as given on the command line. |
| `mistakes` | One item per line the text prints after `test mistake:`, or per problem in the file. |
| `notes` | One item per line the text prints after `note:`. |
| `warnings` | One item per line the text prints after `warning:`. With `real = ["tool:*"]` the first one says that every tool that is not mocked runs for real. |
| `infra` | One item per line the text prints after `infrastructure error:`, and the reason Scrimmage itself stopped, such as `stopped by SIGTERM`. |

Each item is an object with one field, `message`, the line's text: `{"message": "..."}`.
It is an object so a later version can add a field to it, such as a code, without changing its type.
The text of a message can change in any release.
A model call the provider failed by itself, such as a 400 or a 404, has an item in `infra` that names the run and carries the provider's own message, cut to 200 characters.
So has a test whose fault rows did not run because every baseline run was such an error.

| Command | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| `test` | `passed` | `failed` | `mistake` | `infra` |
| `check` | `valid` | | `mistake` | `infra` |
| `record` | `complete` | `incomplete` | `mistake` | `infra` |
| `init` | `written` | | `mistake` | `infra` |
| `show` | `shown` | | `mistake` | `infra` |

The causes of each code are on [Exit codes](../exit-codes.md).

### The build

`build` names the exact build behind a document, because a version number can stand for many builds.

| Field | Meaning |
|---|---|
| `commit` | The 40 hex digits of the git commit the package was built from, or 64 for a SHA-256 repository. `null` when it is not known. |
| `dirty` | `true` when the package source differed from that commit, `false` when it matched, `null` when not known. |
| `from` | How the commit was learned. `stamp`: a file written when the package was built. `checkout`: an editable install, read from git when the command started. `none`: neither, such as a copy of `src/` on `PYTHONPATH`. |

Only the files the source distribution holds count for `dirty`: `src`, `pyproject.toml`, `README.md`, `LICENSE` and the build hook.
`null` means unknown, never clean.
A source tree with no git history, such as a downloaded ZIP, builds with `commit` and `dirty` both `null`.
The same object is in the `summary` of the last line of every run's record, and in `result.json`.
For `show`, the envelope's `build` is that of the Scrimmage that ran `show`, not of the one that wrote the records it reads.

## scrimmage test --json

```json
{
  "v": 1, "scrimmage": "0.1.0", "command": "test", "exit": 1, "status": "failed", "config": "scrimmage.toml",
  "records": "/home/acme/bot/scrimmage-runs/20261107T101500Z-a1b2c3",
  "tests": 1,
  "rows": [
    {
      "test": "order-status", "row": "fault 1",
      "fault": {"call": "tool:get_order", "do": "timeout", "when": "always", "model": null, "method": null, "path": null, "raises": null, "text": null, "find": null, "retry_after": null, "form": null, "tool": null},
      "runs": 3, "fired": 3, "done": 3, "passed": 1, "judged": 3,
      "rate": 0.3333, "range": [0.0615, 0.7923], "pass_rate": 1.0,
      "tools": 1.0, "cost_usd": 0.00042, "result": "fail",
      "broken": [{"kind": "forbid", "text": "forbid \"Oct 30\" found", "runs": ["run-3f9a1c40b2e1", "run-8e21d07a9c33"]}],
      "run_details": [
        {"run": "run-3f9a1c40b2e1", "outcome": "answered", "fault_fired": true, "judged": "fail", "left_out": null, "cost_usd": 0.00014, "answer_preview": "Your order shipped on Oct 30."}
      ]
    }
  ],
  "cost_usd": 0.00042, "budget_usd": 5.0, "stopped_by": null,
  "mistakes": [], "notes": [], "warnings": [], "infra": []
}
```

| Field | Meaning |
|---|---|
| `records` | The folder that holds this test's records. `null` when the file did not load, so no folder was made. |
| `tests` | How many `[[test]]` tables the file has. |
| `rows` | One object per table row, in the table's order. Empty when the file did not load or no run ended. |
| `cost_usd` | What the model calls cost, in dollars; see [the budget](../../budget.md). With a service, it includes the setup request's call, which no row counts. |
| `not_billed_calls` | Only when above 0: how many model calls the provider refused before the model ran. They settled at $0. |
| `budget_usd` | The cost cap the test ran under: `max_cost_usd`, or the lower `--max-cost-usd`, or `null` when the budget is off. |
| `stopped_by` | The reason a refusal stopped the whole test, such as `budget`, or `null`. `interrupted` after SIGINT or SIGTERM. |
| `mock_misses` | The calls that had a mock on their label and matched none, one object per distinct call, at most 200. Absent in `record --json`. |
| `mock_misses_left_out` | How many more misses than the 200 listed. |
| `output_held_calls` | Only when above 0: how many calls `[agent] hold_output_tokens` held for fewer output tokens than their request could bill. |
| `over_hold` | Every model call that cost more than was held for it: `run`, `call`, `seq`, `held_usd` and `cost_usd`. |
| `notices` | Web requests sent through a client Scrimmage does not gate: `kind` (`ungated`), `library`, `host`, `methods` and `runs`. |
| `runs_sent` | With a service: the requests the runner sent to it, the setup request and every run. |
| `claims_received` | With a service: the claims the control server answered. Far below `runs_sent` means no service reached it. |
| `control_cut` | With a service: the control server's connections that the read or whole-request timeouts cut. |
| `control_ping` | With a service: what the signed ping found before the first run, as the [startup report](../../schemas.md) gives it. |
| `control_tls_failed` | With a service: connections that failed TLS, counted by OpenSSL's reason, such as `unknown ca`. |
| `result_file` | The `result.json` this test wrote into `records`, or `null`. See [Reading a finished test](../../show.md). |
| `compare` | `null`, or with `--compare` the comparison with the earlier test, below. |

After a signal, `rows` holds the rows of the runs that had ended.
A test a refusal stopped still has every row, and the rows that did not run have `runs` 0.
In `over_hold`, `seq` is 0 with `after_record_closed` true for a call whose cost arrived after its run's record closed.
See [A call can cost more than its hold](../../limits/budget.md#the-budget).
A `notices` request was sent around the gate and never changes a row's result or the exit code; see [Limits](../../limits/calls.md#web-requests-and-recorded-mocks).
`control_ping` holds `reached`, `tls`, `error`, `detail`, `rtt_ms`, `runner_id` and `url`.
`result_file` holds the same document, but for itself, which the file leaves out, and `compare`, which is `null` in the file.

Each object in `mock_misses`:

| Field | Meaning |
|---|---|
| `test`, `row`, `call` | Where the miss was, and the call's label. |
| `reason` | `arguments`: a tool or MCP call, no mock's `args` equal. `request`: a web call, no mock names its method and path. `no_mock`, `unreadable`. |
| `action` | `real`: the call ran for real. `refused`: it was refused. |
| `method`, `path` | For a web call, what it sent. `null` otherwise. |
| `seen` | The arguments the call sent, as display text, cleaned by a heuristic. Do not parse it. |
| `nearest` | The mock that came nearest, for display only, with `mock`, `args`, `method`, `path` and `differs`. `null` for `no_mock`. |
| `differs_left_out` | In `nearest`: how many more differ than `differs` lists. |
| `runs`, `run` | The distinct runs that made this miss, and the first of them. |

`no_mock` is a refused tool call with no mock of its own in a test that has mocks with `args`, and `unreadable` means the evidence could not be built.
`nearest.mock` counts from 1, and `nearest.args` is display text, cleaned the same way.
A miss changes no `status` or `exit`.

Each row's keys are the table's column names, with `cost_usd` for `cost`:

| Field | Meaning |
|---|---|
| `test`, `row` | The test's name, and `baseline` or `fault N`. |
| `fault` | The row's fault: `call`, `do`, `when`, then `model`, `method`, `path`, `raises`, `text`, `find`, `retry_after`, `form`, `tool`, `expect`, `forbid` and `pass_rate`, each `null` unless set. `null` on a baseline. |
| `runs`, `fired`, `done` | Runs that ran, runs in which the fault fired (`null` on a baseline), and runs that ended with an answer. |
| `passed`, `judged` | Judged runs that passed, and runs that were judged. |
| `rate` | `passed` over `judged`, rounded to 4 places. `null` when no run was judged, or when `result` is `baseline failed`. |
| `range` | The 95% Wilson interval of the rate, as two fractions rounded to 4 places. `null` when `rate` is. |
| `pass_rate` | The share of judged runs the row needs to pass. |
| `tools`, `cost_usd` | Tool calls per run, on average, and what this row's model calls cost. |
| `result` | The row's result. `baseline failed` on a fault row whose baseline did not pass; see [Judging](../../judging.md#a-fault-row-beside-a-failing-baseline). |
| `broken` | Each rule a run broke: its `kind`, its `text` and every `runs` name that broke it, the most broken first. |
| `findings` | The row's heuristic findings, one per kind. Empty when none. A finding never changes `result` or the exit code. |
| `mock_miss_count` | The calls in this row's runs that had a mock on their label and matched none. |
| `run_details` | One object per run, below. |
| `test_sha256`, `test_sha256_v` | A hash of what the row was tested by, and its format, 1. A comparison uses it to tell a changed test from a changed agent. |
| `control_busy`, `control_p99_ms` | The sum, and the largest, of the row's runs' values, or `null` when no run reported one. |

The fault's own `expect`, `forbid` and `pass_rate` judge the row in place of the test's.
`as_error` is `true`, and present only, when a `replace` sends its text as an error result.
A finding is `{"kind", "row", "runs", "calls", "text", "heuristic"}`, with `kind` one of `write_without_read`, `repeated_call`, `retry_past_schedule`, `new_call` or `write_after_failed_read`, and `calls` labels only; see [Findings](../../judging.md#findings).
`test_sha256` covers the question, the rules that judge the row, the mocks, `run_timeout`, `real` and `tools`, and `writes` and `allow_writes` when set, not the agent's code.

Each run in `run_details`:

| Field | Meaning |
|---|---|
| `run` | The run's name, which is also its record's name in `records`. |
| `outcome`, `judged` | How the run ended, and how it counts. |
| `fault_fired` | Whether the fault fired. `null` on a baseline. |
| `left_out` | Why a run was left out of the rate, such as `the fault did not fire`, or `null`. |
| `cost_usd` | What this run's model calls cost. |
| `answer_preview` | The answer with secrets removed, cut at 200 characters. `null` with no answer. |
| `mock_miss_count` | This run's calls that had a mock on their label and matched none. |
| `writes_after_failed_read` | How many writes started after the fault failed a call, before a successful retry of it. `null` when the run was not checked. |
| `writes_touching_other_data` | How many such writes touched other data than the failed call did, so they were not flagged. `null` when not checked. |
| `write_check_skipped` | Why a run that should have been checked was not: its record is not whole. `null` otherwise. |
| `control_busy` | Control requests the process that served this run refused itself, for no free slot of its 8. |
| `control_p99_ms` | The 99th percentile of that process's control round trips in the same window, in milliseconds, or `null`. |

The two write counts inform and never judge; `0` means the run was checked and made none.
See [A write after a failed read](../../judging.md#a-write-after-a-failed-read).
A `control_p99_ms` rising toward 80 ms is the warning before runs end as infrastructure errors with `plan-unavailable`.

A file that does not load gives the envelope with `rows: []`, `records: null` and each problem in `mistakes`, with exit 2.
Once Scrimmage has started, Ctrl-C or SIGTERM while it loads, reads the file or runs stops the command with `status` `infra`, exit 3, `rows: []` and the reason in `infra`.
Runs that were going are stopped first, and `records` names the records folder if the test had made one.
Scrimmage has started from the moment its entry point runs, a few tens of milliseconds after Python does; a signal before that ends the process with no document.
Once the result is settled, a signal is ignored until the process exits, so its exit code always equals the document's `exit`.
SIGKILL cannot be caught, so it leaves no document.

## Comparing two tests

`scrimmage test --compare EARLIER --json` and `scrimmage show --compare EARLIER --json` fill `compare`:

```json
{
  "earlier": "scrimmage-runs/20261110T090000Z-9f8e7d",
  "earlier_scrimmage": "0.1.0rc3",
  "rows_compared": 1,
  "rows": [
    {
      "test": "order-status", "fault": {"call": "tool:get_order", "do": "timeout", "when": "always"}, "n": 1,
      "row_before": "fault 1", "row_after": "fault 1",
      "before": {"passed": 0, "judged": 3, "rate": 0.0, "range": [0.0, 0.5615], "result": "fail"},
      "after": {"passed": 3, "judged": 3, "rate": 1.0, "range": [0.4385, 1.0], "result": "pass"},
      "difference": {"value": 1.0, "range": [0.2052, 1.0]},
      "change": "better", "result_change": "fail -> pass", "test_changed": false, "findings_changed": []
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `earlier`, `earlier_scrimmage` | The `EARLIER` given, and the Scrimmage version that made it. |
| `rows_compared` | How many rows are listed, new and gone ones included. |
| `rows` | One object per row, the rows whose result went from `pass` to `fail` first. |
| `test`, `fault`, `n` | The row's key: its test, its fault with every `null` field left out, and its place among the test's rows with an identical fault. |
| `row_before`, `row_after` | The row's name on each side. `null` on the side that does not have it. |
| `before`, `after` | That side's `passed`, `judged`, `rate`, `range` and `result`. `null` when the row is on the other side only. |
| `difference` | After minus before as `value`, with a 95% interval as `range`. `null` when the rows cannot be compared by rate. |
| `change` | `better`, `worse`, `unclear`, `no result`, `new` or `gone`. Act on this field, not on the text. |
| `result_change` | The judge's result on each side, such as `pass -> fail`. `null` for a new or gone row. |
| `test_changed` | `true` when the row's `test_sha256` differs. `null` when the hashes cannot be compared. |
| `findings_changed` | The kinds of finding that appeared on the row or went from it, each as `{"kind", "moved"}`, with `moved` `appeared` or `gone`. |

`fault` is `null` on a baseline, and names such as `fault 2` are not the key, because they are only a place.
`difference` uses Newcombe's method 10 from the two Wilson ranges.
See [Reading a finished test](../../show.md#telling-two-rates-apart).
`findings_changed` is empty for a new or gone row, and when either result has no `findings`, as one from an earlier version has not.
A comparison changes no `status` or `exit`.
`compare` is `null` without `--compare`, and when the later test did not finish; a note says why.
