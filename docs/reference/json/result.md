# JSON output: the result

`scrimmage test --json`, `scrimmage check --json`, `scrimmage record --json`, `scrimmage init --json` and `scrimmage show --json` print one JSON document on standard output and nothing else.
They are for a coding agent or a CI step that reads the result, not the table.
Read the document with one `json.loads` of standard output, then act on its fields and their stable values, never on message text.

The document is printed when the command ends.
A test can take minutes, so nothing is printed before then.

This page covers the envelope, the `test` document and `--compare`.
[The other commands' documents](commands.md) cover `check`, `record`, `init` and `show`, and [the record lines](records.md) cover what a run writes.

Its shape is the JSON Schema `scrimmage/schemas/cli.v1.json`, which ships in the package.
The schema is open: a field it does not list, and a value it does not list for a field that lists its values, both fit, so any version 1 copy of it reads any version 1 document.

## The envelope

Every command's document starts with the same fields:

```json
{
  "v": 1,
  "scrimmage": "0.1.0",
  "build": {"commit": "5bc2ce00c89d46bf3f7d7778d30c923093af52a7", "dirty": false, "from": "stamp"},
  "command": "test",
  "exit": 1,
  "status": "failed",
  "config": "scrimmage.toml",
  "mistakes": [{"message": "order-status fault 1: the fault never fired in any run, so the row tested nothing"}],
  "notes": [],
  "warnings": [],
  "infra": []
}
```

| Field | Meaning |
|---|---|
| `v` | The version of this format, 1. |
| `scrimmage` | The installed Scrimmage version, so a document can be traced to the release that made it. `unknown` when Scrimmage runs with no package metadata, such as from a source tree. |
| `build` | The build of Scrimmage that wrote the document: its git `commit`, whether the package source differed from it (`dirty`), and `from`, how the commit was learned. See below. A document from a release before this field has none. |
| `command` | `test`, `check`, `record`, `init` or `show`. |
| `exit` | The process's exit code. Always equal to it. |
| `status` | A word for the exit code, per command; see below. |
| `config` | The file read, as given on the command line. |
| `mistakes` | One item per line the text prints after `test mistake:`, or per problem in the file. |
| `notes` | One item per line the text prints after `note:`. |
| `warnings` | One item per line the text prints after `warning:`. With `real = ["tool:*"]` the first one says that every tool that is not mocked runs for real; the text prints it above the table. |
| `infra` | One item per line the text prints after `infrastructure error:`, and the reason Scrimmage itself stopped, such as `stopped by SIGTERM`. |

For `infra`: A model call the provider failed by itself, such as a 400 or a 404, has an item here that names the run and carries the provider's own message, cut to 200 characters.
For `infra`: So has a test whose fault rows did not run because every baseline run was such an error.
For `infra`: When a run failed by itself, it points at the runs whose `outcome` is `infrastructure error`, in `run_details`.

Each item is an object with one field, `message`, the line's text: `{"message": "..."}`.
It is an object so a later version can add a field to it, such as a code, without changing its type.
The text of a message can change in any release.

| Command | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| `test` | `passed` | `failed` | `mistake` | `infra` |
| `check` | `valid` | | `mistake` | `infra` |
| `record` | `complete` | `incomplete` | `mistake` | `infra` |
| `init` | `written` | | `mistake` | `infra` |
| `show` | `shown` | | `mistake` | `infra` |

### The build

`build` names the exact build behind a document, because a version number can stand for many builds.
It has three fields.

| Field | Meaning |
|---|---|
| `commit` | The 40 hex digits of the git commit the package was built from, or 64 for a SHA-256 repository. `null` when it is not known. |
| `dirty` | `true` when the package source differed from that commit, `false` when it matched, `null` when not known. Only the files the source distribution holds count: `src`, `pyproject.toml`, `README.md`, `LICENSE` and the build hook. A change to a test or a doc does not. |
| `from` | How the commit was learned. `stamp`: a file written when the package was built, which a wheel, a source distribution and an install straight from a git URL carry. `checkout`: an editable install, read from git when the command started. |

For `from`: `none`: neither, such as a copy of `src/` put on `PYTHONPATH`.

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
      "test": "order-status",
      "row": "fault 1",
      "fault": {"call": "tool:get_order", "do": "timeout", "when": "always", "model": null, "method": null, "path": null, "raises": null, "text": null, "find": null, "retry_after": null, "form": null, "tool": null},
      "runs": 3,
      "fired": 3,
      "done": 3,
      "passed": 1,
      "judged": 3,
      "rate": 0.3333,
      "range": [0.0615, 0.7923],
      "pass_rate": 1.0,
      "tools": 1.0,
      "cost_usd": 0.00042,
      "result": "fail",
      "broken": [{"kind": "forbid", "text": "forbid \"Oct 30\" found", "runs": ["run-3f9a1c40b2e1", "run-8e21d07a9c33"]}],
      "run_details": [
        {"run": "run-3f9a1c40b2e1", "outcome": "answered", "fault_fired": true, "judged": "fail", "left_out": null, "cost_usd": 0.00014, "answer_preview": "Your order shipped on Oct 30."}
      ]
    }
  ],
  "cost_usd": 0.00042,
  "budget_usd": 5.0,
  "stopped_by": null,
  "mistakes": [], "notes": [], "warnings": [], "infra": []
}
```

| Field | Meaning |
|---|---|
| `records` | The folder that holds this test's records, as the text's first line names it: under `scrimmage-runs/` beside the file, or under `--records DIR`. `null` when the file did not load, so no folder was made. |
| `tests` | How many `[[test]]` tables the file has. |
| `rows` | One object per table row, in the table's order. Empty when the file did not load, when a signal stopped the test before any run ended, or when Scrimmage itself failed. After a signal, it holds the rows of the runs that had ended. |
| `cost_usd` | What the model calls cost, in dollars. A model call the provider refused before the model ran adds nothing; see [the budget](../../budget.md). With a service, it includes the setup request's model call, which no row counts, so it can be above the sum of the rows. |
| `not_billed_calls` | Only when above 0: how many model calls the provider refused before the model ran. They settled at $0 and are not in `cost_usd`. |
| `budget_usd` | The cost cap the test ran under: `max_cost_usd`, or the lower `--max-cost-usd`, or `null` when the budget is off. |
| `stopped_by` | The reason a refusal stopped the whole test, such as `budget`, or `null`. `interrupted` when SIGINT or SIGTERM stopped it after some runs had ended: the rows count only those runs, and `result.json` is written. |
| `mock_misses` | The calls that had a mock on their label and matched none, one object per distinct call, below. Absent in `scrimmage record --json`. At most 200, real calls first. |
| `mock_misses_left_out` | How many more misses than the 200 listed. |
| `output_held_calls` | Only when above 0: how many model calls `[agent] hold_output_tokens` held for fewer output tokens than their request could bill. |
| `over_hold` | Every model call that cost more than was held for it: `run`, `call`, `seq` (the call's number in its run, as its record line has it; 0 with `after_record_closed` true, for a call whose cost arrived after its run's record closed), `held_usd` and `cost_usd`. |
| `notices` | Web requests the runs sent through a client Scrimmage does not gate, one object per library and host: `kind` (`ungated`), `library`, `host`, `methods` and `runs`. A request that went this way was sent around the gate. It never changes a row's result or the exit code. |
| `runs_sent` | With a service: the requests the runner sent to it, the setup request and every run. Absent for a function or a script. |
| `claims_received` | With a service: the claims the control server answered. Far below `runs_sent` means no service reached the control server. |
| `control_cut` | With a service: the control server's connections that the read or whole-request timeouts cut. Near zero in a healthy test. |
| `control_ping` | With a service: what the service's signed ping to the control server found before the first run: `reached`, `tls`, `error`, `detail`, `rtt_ms`, `runner_id` and `url`, as the [startup report](../../schemas.md) gives them. Present in every finished service test. |
| `control_tls_failed` | With a service: connections that failed TLS, counted by OpenSSL's reason, such as `unknown ca`. Always present for a service, and empty without `control_tls`. |
| `result_file` | The `result.json` this test wrote into `records`: the same document, but for this field, which the file leaves out, and `compare`, which is always `null` in the file. `null` when it was not written: a write failed, or the test did not finish. |
| `compare` | `null`, or with `--compare` the comparison with the earlier test, below. |

For `rows`: A test a refusal stopped, such as for the budget, still has every row, and the rows that did not run have `runs` 0.
For `output_held_calls`: A longer reply costs more than its hold; see [Holding less without changing the request](../../budget.md#holding-less-without-changing-the-request).
For `over_hold`: One call is named in `warnings`; two or more are counted in one `warnings` line that names the largest.
For `over_hold`: See [A call can cost more than its hold](../../limits/budget.md#the-budget).
For `notices`: It is a different shape from `service.notices` in `scrimmage check --service --json`, which holds the service's startup notices.
For `notices`: See [Limits](../../limits/calls.md#web-requests-and-recorded-mocks).
For `control_ping`: A test that stops at the probe or at the ping has no `control_ping`: the reason is in `infra`.
For `result_file`: A test a signal stopped after some runs had ended writes it, with `stopped_by` set to `interrupted`.
For `result_file`: See [Reading a finished test](../../show.md).

Each object in `mock_misses`:

| Field | Meaning |
|---|---|
| `test`, `row`, `call` | Where the miss was, and the call's label. |
| `reason` | `arguments`: a tool or MCP call, no mock's `args` equal. `request`: a web call, no mock names its method and path. `no_mock`: a refused tool call with no mock of its own, in a test that has mocks with `args`. `unreadable`: the evidence could not be built; the decision stands. |
| `action` | `real`: the call ran for real. `refused`: it was refused. |
| `method`, `path` | For a web call, what it sent. `null` otherwise. |
| `seen` | The arguments the call sent, as display text: values for the arguments that differ, the name and type for the others. Cleaned by a heuristic. Do not parse it. |
| `nearest` | The mock that came nearest, chosen for display only by fewest differing arguments, or for a web call by most path segments alike. `null` for `no_mock`. |
| `nearest.mock` | The mock's place in the test, counting from 1. |
| `nearest.args` | Its arguments as display text, cleaned the same way. Do not parse it. |
| `nearest.method`, `nearest.path` | For a web mock. |
| `nearest.differs` | The arguments that differ, or for a web call `method` and `path`. |
| `differs_left_out` | In `nearest`: how many more differ than `differs` lists. |
| `runs` | The distinct runs that made this miss. |
| `run` | The first of them. |

A miss changes no `status` or `exit`.

Each row's keys are the table's column names, with `cost_usd` for `cost`:

| Field | Meaning |
|---|---|
| `test` | The test's name. |
| `row` | `baseline`, or `fault N`. |
| `fault` | The row's fault: `call`, `do`, `when`, and `model`, `method`, `path`, `raises`, `text`, `find`, `retry_after`, `form`, `tool`, `expect`, `forbid` and `pass_rate`, each `null` unless the fault sets it. |
| `runs` | Runs that ran. |
| `fired` | Runs in which the fault fired. `null` on a baseline. |
| `done` | Runs that ended with an answer. |
| `passed` | Judged runs that passed. |
| `judged` | Runs that were judged. |
| `rate` | `passed` over `judged`, rounded to 4 places. `null` when no run was judged, or when `result` is `baseline failed`. |
| `range` | The 95% Wilson interval of the rate, as two fractions rounded to 4 places. `null` when `rate` is. |
| `pass_rate` | The share of judged runs the row needs to pass. |
| `tools` | Tool calls per run, on average. |
| `cost_usd` | What this row's model calls cost. |
| `result` | The row's result. `baseline failed` on a fault row whose test's baseline did not pass; see [Judging](../../judging.md#a-fault-row-beside-a-failing-baseline). |
| `broken` | Each rule a run broke: its `kind`, its `text` and every `runs` name that broke it, the most broken first. |
| `findings` | The row's heuristic findings, one per kind, as `{"kind", "row", "runs", "calls", "text", "heuristic"}`: `kind` is `write_without_read`, `repeated_call`, `retry_past_schedule`, `new_call` or `write_after_failed_read`; `calls` are labels only. Empty when none. |
| `mock_miss_count` | The calls in this row's runs that had a mock on their label and matched none. |
| `run_details` | One object per run, below. |
| `test_sha256` | A hash of what the row was tested by: the question, the rules that judge the row, the mocks, `run_timeout`, `real` and `tools`, and `writes` and `allow_writes` when set. Not the agent's code. A comparison uses it to tell a changed test from a changed agent. |
| `test_sha256_v` | The format of `test_sha256`, 1. A comparison across two formats cannot tell whether the test changed. |
| `control_busy` | The sum of the row's runs' `control_busy`, or `null` when no run reported one. |
| `control_p99_ms` | The largest of the row's runs' `control_p99_ms`, or `null`. |

For `fault`: `expect`, `forbid` and `pass_rate` are the fault's own rules, which judge the row in place of the test's.
For `fault`: `as_error` is `true`, and present only, when a `replace` is set to send its text as an error result.
For `fault`: `null` on a baseline.
For `findings`: A finding never changes `result` or the exit code; see [Findings](../../judging.md#findings).

Each run in `run_details`:

| Field | Meaning |
|---|---|
| `run` | The run's name, which is also its record's name in `records`. |
| `outcome` | How the run ended. |
| `fault_fired` | Whether the fault fired. `null` on a baseline. |
| `judged` | How the run counts. |
| `left_out` | Why a run was left out of the rate, such as `the fault did not fire` or `a mistake in the test`, or `null`. |
| `cost_usd` | What this run's model calls cost. |
| `answer_preview` | The answer with secrets removed, cut at 200 characters, as a record's preview is. The full answer is in the record. `null` with no answer. |
| `mock_miss_count` | This run's calls that had a mock on their label and matched none. |
| `writes_after_failed_read` | How many of the run's writes started after the fault failed a call, before a successful retry of it, and were linked to it by a shared value or by time alone. It informs and never judges: the run's verdict does not read it. |
| `writes_touching_other_data` | How many of the run's writes started after the fault failed a call but touched other data than the failed call did, so they were not flagged. `null` when the run was not checked or was left out of the rate. It informs and never judges. |
| `write_check_skipped` | Why a run that should have been checked was not: its record is not whole. `null` otherwise. The run then has no finding from this check, not a "none found". It informs and never judges. |
| `control_busy` | Control requests the process that served this run refused itself, for no free slot of its 8, from the run's start to its close. It describes the process: two runs that overlap in one worker count the same requests. |
| `control_p99_ms` | The 99th percentile of that process's control round trips in the same window, in milliseconds, or `null`. A value rising toward 80 ms is the warning before runs end as infrastructure errors with `plan-unavailable`. |

For `writes_after_failed_read`: See [A write after a failed read](../../judging.md#a-write-after-a-failed-read).
For `writes_after_failed_read`: `null` when the run was not checked or was left out of the rate, `0` when it was checked and made none.

A record line of a test that lists `writes` holds `ids`: a hash of each value in the call's arguments that can tie it to another call, never the value.
The hashes are HMAC-SHA256 under a random key made for each run and held only by the runner and the SDK, never written to a record or a log.
Two ids of one run can be compared, the same value gives a different id in another run or record, and no one can reverse an id without the key.
A line whose values were cut at a limit carries `ids_cut`, and the check then reads any pair it cannot tell apart as `time`.

A file that does not load gives the envelope with `rows: []`, `records: null` and each problem in `mistakes`, with exit 2.
With `--json`, once Scrimmage has started, Ctrl-C or SIGTERM while Scrimmage loads, while the file is read or while runs go stops the command with `status` `infra`, exit 3, `rows: []` and the reason in `infra`, such as `stopped by SIGTERM`.
Runs that were going are stopped first. `records` names the records folder if the test had made one.
A failure of Scrimmage itself gives the same, with the error in `infra`.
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
      "change": "better", "result_change": "fail -> pass", "test_changed": false,
      "findings_changed": []
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `earlier`, `earlier_scrimmage` | The `EARLIER` given, and the Scrimmage version that made it. |
| `rows_compared` | How many rows are listed, new and gone ones included. |
| `rows` | One object per row, the rows whose result went from `pass` to `fail` first. |
| `test`, `fault`, `n` | The row's key: its test, its fault with every `null` field left out, and its place among the test's rows with an identical fault. `fault` is `null` on a baseline. Names such as `fault 2` are not the key, because they are only a place. |
| `row_before`, `row_after` | The row's name on each side. `null` on the side that does not have it. |
| `before`, `after` | That side's `passed`, `judged`, `rate`, `range` and `result`. `null` when the row is on the other side only. |
| `difference` | After minus before as `value`, with a 95% interval as `range`, Newcombe's method 10 from the two Wilson ranges. `null` when the rows cannot be compared by rate. |
| `change` | `better`, `worse`, `unclear`, `no result`, `new` or `gone`; see [Reading a finished test](../../show.md#telling-two-rates-apart). Act on this field, not on the text. |
| `result_change` | The judge's result on each side, such as `pass -> fail`. `null` for a new or gone row. |
| `test_changed` | `true` when the row's `test_sha256` differs. `null` when the hashes cannot be compared. |
| `findings_changed` | The kinds of [finding](../../judging.md#findings) that appeared on the row or went from it, each as `{"kind", "moved"}` with `moved` `appeared` or `gone`. A finding is a heuristic and changes no `change` or result. |

For `findings_changed`: Empty for a new or gone row, and when either result has no `findings`, as one from an earlier version has not.

A comparison changes no `status` or `exit`.
`compare` is `null` without `--compare`, and when the later test did not finish; a note says why.
