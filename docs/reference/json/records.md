# JSON output: records and the other documents

This page covers `scrimmage check --json`, `scrimmage record --json`, `scrimmage init --json` and `scrimmage show --json`, the lines a run writes to its record, and the values a field may take.
Every document starts with the envelope on [the result page](result.md#the-envelope).
`test` and `--compare` are on [the result page](result.md).

## scrimmage check --json

```json
{
  "v": 1, "scrimmage": "0.1.0", "command": "check", "exit": 0, "status": "valid", "config": "scrimmage.toml",
  "summary": {"tests": 2, "rows": 5, "runs": 15, "tools": 4, "budget_usd": 5.0, "real": ["tool:check_inventory"], "entry": {"kind": "function", "value": "acme.agent:answer"}},
  "mistakes": [], "notes": [], "warnings": [], "infra": []
}
```

| Field | Meaning |
|---|---|
| `summary` | What the file holds: `tests`, `rows`, the `runs` a test would start, the `tools` listed, `budget_usd`, `real`, `entry`, `prices`, `service_tier` and `price_sources`. `null` when the file does not load. |
| `real`, `service_tier` | In `summary`: the labels under `[agent] real`, as the file writes them, and `[agent] service_tier`, or `null`. |
| `prices` | In `summary`: each model `[agent.prices]` prices, with its rates in dollars per million tokens and `null` for a rate it does not set. |
| `price_sources` | In `summary`: where prices come from, in order of authority: `source`, `provider`, `as_of` and the number of `models`. |
| `entry` | In `summary`: the entry point a test would start, its `kind`, `function` or `command`, and its `value`. |
| `service` | Only with `--service`, and only when the service answered as a gated one: what it reported. Absent otherwise. |
| `url`, `pid`, `python`, `executable` | In `service`: the service's address as the file writes it, the process that answered, its Python version string and executable. |
| `gates`, `tools`, `tools_match` | In `service`: the entry gates installed in the process that answered, such as `asgi`; the tools its gates swap; and whether they are exactly the tools the file lists. |
| `sdk`, `runner_sdk` | In `service`: the version of `scrimmage` in the service, and in the command. A test runs only when they are equal. |
| `control`, `notices` | In `service`: the service's ping to the control server, as the [startup report](../../schemas.md) holds it, and the notices the service held when it answered. |

With `--runs N`, `runs` counts what `scrimmage record --runs N` would start: one baseline per test, N times.
`prices` has `input`, `output`, `cached_input`, `cache_write_30m`, `cache_write_12h`, `cache_write_5m` and `cache_write_1h` for each model, and its `tiers` and its `long` rates, with `above`, if it has any.
Any other model is priced from `scrimmage-runs/prices.toml` if there is one, and from the shipped price file otherwise.
A price of 0 makes that model's calls free against the budget.
A file with sections for two providers is listed twice in `price_sources`, and `provider` and `as_of` are `null` for `[agent.prices]`, which is flat.

## scrimmage record --json

```json
{
  "v": 1, "scrimmage": "0.1.0", "command": "record", "exit": 1, "status": "incomplete", "config": "scrimmage.toml",
  "out": "scrimmage.recorded.toml", "records": "scrimmage-runs/20261107T101500Z-a1b2c3", "cost_usd": 0.0012, "budget_usd": 5.0,
  "numbers": {"calls_seen": 4, "calls_written": 3, "runs": 1, "runs_recorded": 1, "argument_sets_seen": 1, "argument_sets_written": 1},
  "tests": [
    {
      "test": "order-status", "run": "run-3f9a1c40b2e1", "outcome": "answered",
      "runs": [{"run": "run-3f9a1c40b2e1", "outcome": "answered", "calls_seen": 4, "calls_written": 3, "cost_usd": 0.0012}],
      "not_started": 0,
      "written": [{"call": "tool:get_user", "method": null, "path": null, "calls": 1, "removed": [{"key": "access_token", "rule": "key_name"}]}],
      "kept": [{"call": "tool:refund_order", "mock": 1}],
      "skipped": [{"call": "http:sts.amazonaws.com", "method": "POST", "path": "/", "code": "credential", "calls": 1}],
      "manual": [{"call": "tool:get_invoice", "code": "unsavable", "method": null, "path": null, "calls": 1, "message": "returns: a bytes, which a mock cannot hold", "instead": null}],
      "argument_sets": [{"call": "tool:get_user", "seen": 1, "written": 1, "sets": [{"runs": 1, "mock": 2, "code": null}]}]
    }
  ],
  "mistakes": [], "notes": [], "warnings": [{"message": "the mocks hold replies from real systems, which can hold customer data; check them before you commit them"}], "infra": []
}
```

| Field | Meaning |
|---|---|
| `out` | The file written, whole. `null` means nothing was written; the reason is in `mistakes`, `infra` or `notes`. |
| `records` | The folder that holds this record's run, or `null` when no run started. |
| `cost_usd` | What the model calls cost, in dollars. |
| `budget_usd` | The cost cap the record ran under, or `null` when the budget is off or no run started. |
| `stopped_by` | The reason a refusal stopped it, such as `budget`, as in `scrimmage test`, or `null`. A stop on the budget writes nothing. |
| `numbers` | `calls_seen`, the real tool, MCP and web calls that no other call made, less the credential requests, and `calls_written`, those whose level was written whole. |
| `runs` | In `numbers`: the runs of each test that `--runs` asked for. In a test: one object per run. In a written mock: how many runs saw its key. |
| `runs_recorded` | In `numbers`: the runs whose calls were read, in tests with nothing wrong. |
| `argument_sets_seen`, `argument_sets_written` | In `numbers`: the distinct tool and MCP calls, by label and arguments, that ran for real, and the ones with a mock of their own. |
| `tests` | One object per test that ran, with `test`, `run`, `outcome` and the fields below. |
| `outcome` | How the test's runs ended: `answered` if every run answered, else the outcome of the first run that did not. |
| `not_started` | In a test: the runs of the number asked for that never started, for any cause. |
| `written` | Each mock written: `call`, `method` and `path`, `calls` and `removed`, each secret taken out with its `key` and its `rule`. |
| `kept`, `skipped` | Each team mock used, with its `call` and `mock`, its place in the test from 1. Each call skipped, with its `code`, `calls`, and `method` and `path` for a web request. |
| `manual` | Each call that could not be written: `call`, `code`, `message`, `calls`, `method`, `path` and `instead`. |
| `instead` | The mock written in this call's place, so it needs nothing from you. `null` when you must write it. |
| `argument_sets` | In a test: for each tool or MCP label that ran for real, `call`, `seen`, `written` and `sets`. No argument value is in it, as a document reaches CI logs. |
| `mocks_text` | Only when the file's layout could not take the mocks: the mocks, for you to copy in. `out` is then `null`. |

In `written`, `method` and `path` are `null` for a tool or MCP call, and `rule` is `pattern` or `key_name`; `key` is `null` for a pattern match in plain text.
Each set of `argument_sets` has `runs` (how many runs sent it), `mock` (its place among the output test's mocks from 1, or `null`) and `code` (the code it is listed with, or `null`).
The values are in the file's comments and in the text.
The diff is in the text output only: compare `config` with `out` to see it.
With `--runs` above 1, the line the text form prints before the first run is the first of `notes`, so standard error stays empty.

## scrimmage init --json

```json
{
  "v": 1, "scrimmage": "0.1.0", "command": "init", "exit": 0, "status": "written", "config": "scrimmage.toml",
  "out": "scrimmage.toml",
  "entry": {"kind": "function", "value": "support.agent:answer", "guess": false, "candidates": [{"value": "support.agent:answer", "why": "one argument, named question, in a module that imports openai"}]},
  "probe": {"ran": true, "function": "support.agent:answer", "outcome": "stopped at POST /v1/chat/completions on gateway.acme.internal, refused before it was sent"},
  "numbers": {"tools_offered": 4, "tools_mapped": 4},
  "tools": [{"path": "support.desk:Desk.lookup_ticket", "name": "lookup_ticket", "found_by": "probe"}],
  "adapter_tools": [], "unresolved": [],
  "model_hosts": [{"host": "gateway.acme.internal", "provider": "openai", "found_by": "probe"}],
  "mistakes": [], "notes": [{"message": "the probe ran your code up to the first model request that offers tools (passing up to 5 that offer none); ..."}], "warnings": [], "infra": []
}
```

| Field | Meaning |
|---|---|
| `out` | The file written. A non-null value means it was written, whole. `null` means nothing was written. |
| `entry` | The entry point: `kind`, `value`, `guess` (true when init chose it by reading the code, false when `--probe` named it) and `candidates`, best first, each with a `value` and a `why`. `null` when none was found. |
| `probe` | `ran`, whether a probe ran, `function`, and `outcome`, what ended it, in words. `{"ran": false, "function": null, "outcome": null}` without `--probe`. |
| `numbers` | `tools_offered`, the names the probe's request offered, and `tools_mapped`, those written as one path. `null` when no request offered a tool. |
| `tools`, `adapter_tools` | Each tool written: its import `path`, the `name` the model sees, and `found_by`. And the tools a framework's adapter sees, which need no `tools` list. |
| `unresolved` | Each name that could not be mapped to one path: `name`, `candidates` and `problem`. |
| `model_hosts` | Each host to name under `model_hosts`: `host`, `provider` and `found_by`. The built-in hosts are left out. |
| `example` | Only with `scrimmage init --example`: the `folder` written and its `files`, as paths under it. `out` is then the `scrimmage.toml` written. |

## scrimmage show --json

```json
{
  "v": 1, "scrimmage": "0.1.0", "command": "show", "exit": 0, "status": "shown",
  "config": "scrimmage-runs/20261111T101500Z-a1b2c3", "records": "scrimmage-runs/20261111T101500Z-a1b2c3",
  "result": {"v": 1, "command": "test", "rows": ["..."]},
  "runs": [
    {
      "run": "run-3f9a1c40b2e1", "test": "order-status", "row": "fault 1", "outcome": "answered", "judged": "fail", "left_out": null,
      "broken": [{"kind": "forbid", "text": "forbid \"Oct 30\" found"}], "answer_preview": "Your order shipped on Oct 30.",
      "lines": [{"ms": 412, "call": "tool:get_order", "kind": "tool", "action": "fault", "came_back": "TimeoutError: injected (injected)", "depth": 0, "mock_miss": false}],
      "lines_left_out": 0, "log_tail": null,
      "suggestions": [{"code": "forbid_after_fault", "text": "suggestion (a heuristic): the answer holds text the test forbids, ...", "heuristic": true, "evidence": [{"seq": 2, "proc": {"host": "h", "pid": 100, "started": "2026-11-11T10:15:00+00:00"}}]}]
    }
  ],
  "compare": null,
  "mistakes": [], "notes": [], "warnings": [], "infra": []
}
```

| Field | Meaning |
|---|---|
| `config` | `TARGET` as given, or the folder chosen when there was none. |
| `records` | The folder read. `null` when none was found. |
| `result` | The folder's `result.json`, which is a `scrimmage test --json` document. `null` when the folder has none. |
| `runs` | The runs shown: the first failing run of each failing row, or the one run `--run` named. Empty when there is nothing to show. |
| `compare` | `null`, or with `--compare` the comparison on [the result page](result.md#comparing-two-tests). |

Each run in `runs`:

| Field | Meaning |
|---|---|
| `run`, `test`, `row` | The run, and the test and row its record names. |
| `outcome`, `judged`, `left_out` | As in `run_details`. All `null` when the run's record has no summary line, which a note says. |
| `broken` | The rules the run broke, each with its `kind` and `text`. |
| `answer_preview` | The answer with secrets removed, cut at 200 characters. `null` with no answer. |
| `lines`, `lines_left_out` | The run's calls in the order they started, at most 200, and how many more calls the record holds. |
| `log_tail` | For a run that crashed or timed out, the `path` of its log and the last `line` of it, redacted and cut at 200 characters. Otherwise `null`. |
| `suggestions` | Heuristic suggestions, below. Empty for a pass, and when no rule fits. |

Each item in `suggestions` has a `code`, a `text`, `heuristic` and `evidence`.
Read `code`, a stable name for the rule that fired, never `text`, because the wording can change.
`text` starts `suggestion (a heuristic):`, and `heuristic` is always `true`: a suggestion is a rule over the record, not a finding.
`evidence` is what the rule read: `seq` and `proc` of a record line, or `{"summary": true}` for the run's summary line.
The main suggestion comes first, then at most one about a mock that missed, then one per kind of [finding](../../judging.md#findings) the run has, as `finding_` and the kind.
A finding is read for a run that passed too.
See [Reading a finished test](../../show.md#suggestions).

Each item in `lines`:

| Field | Meaning |
|---|---|
| `ms`, `call` | Milliseconds from the run's first call, and the call's label. |
| `kind`, `action` | The kind of call, such as `model`, `tool` or `http`, and what the gate did: `real`, `mock`, `fault` or `refused`. |
| `came_back` | The call's error, or the start of its result, with secrets removed, cut at 80 characters. |
| `depth`, `mock_miss` | 0, or 1 and more for a call made inside another; and `true` when the call had a mock on its label and matched none. |
| `marks` | What the run's record says of this call, as text, such as `a write after a failed read; a heuristic`. Empty for most calls. |

`show`'s output can hold customer data from the records; see [Reading a finished test](../../show.md#redaction-and-what-can-still-be-in-the-output).

## The lines of a run's record

The last line of a run's record, in the records folder, is its summary.
Within `record.v1`, a field is only added, never renamed, removed or given another meaning; see [Schemas](../../schemas.md).
A reader ignores a field it does not know.

A call line's `call` for a process start is `process:` and the program's base name, such as `process:uname`.
A shell started with `shell=True` or `os.system` is `process:sh`, whatever its command.
A program with no plain name is `process:?`.
A record line of a test that lists `writes` holds `ids`: a hash of each value in the call's arguments that can tie it to another call, never the value.
The hashes are HMAC-SHA256 under a random key made for each run and held only by the runner and the SDK, so no one can reverse an id without the key.
A line whose values were cut at a limit carries `ids_cut`, and the check then reads any pair it cannot tell apart as `time`.

### A service run's summary line

A run of an agent [inside a web service](../../services.md) carries three more fields in its summary line.

| Field | Meaning |
|---|---|
| `plan_digest` | HMAC-SHA256, keyed by the service token, of the plan the runner made for this run, without `elapsed_s` and `scrub`. 64 hex characters. |
| `claimed_plan_digest` | The same digest, taken by the process that claimed the run, over the plan its own run state held when it sent its last batch. `null` when that batch never came. |
| `claimed_by` | The process that claimed the run: `{"host": ..., "pid": ...}`. In a pod, `host` is the pod's name. `null` when no process claimed the run. |

The two digests are equal when the process served the plan the runner made.
When they differ, the run is an infrastructure error, with a `plan_changed` notice line in its record.
A claimed run's last batch with no digest is refused, so `claimed_plan_digest` is `null` and the run is an infrastructure error.
Only the digest is kept, never the plan, and it tells a reader nothing about the plan without the service token.
The token file lasts across tests, so it must never sit on the records volume.

### The setup request's summary line

A test of a service first sends one setup request, a baseline run named `setup-` and 12 hex digits.
Its record has a summary line of the same shape as any run's, and nothing in the line says it is a setup.
Only the `setup-` prefix of the file name and the `run` field tells it apart.
It is counted in no row and no run total, and only its cost is in the test's `cost_usd`.
A reader that groups summary lines by `test` and `row` must skip `run` names that start with `setup-`.

### Calls outside any request

A write made outside any request while a service run is open is refused, and the line is written into that run's record, with `reason` `orphan` and `outside` `true`.
`background_entry` is the `background_real` entry that would let the call through, and it is absent when no entry would.
A run with such a line is an infrastructure error, because the run cannot tell the call was not its own.
A read or a model call outside any request that is not listed in `background_real` writes a `lost_context` notice into the record of each open run, and those runs are infrastructure errors.
A call that is listed writes a `background` notice, and it runs.
Both notice lines carry `call` and `background_entry`, such as `http:stock.test GET /items`.

## Values that can grow

`cli.v1.json` is open: a reader ignores a field it does not know.
The fields below take one of a list of values, and a release may add a value to any of them.
A reader that gets a value it does not know reads it as other.

| Field | Values today | A value it does not know |
|---|---|---|
| `command` | `test`, `check`, `record`, `init`, `show` | read as other |
| `status` | `passed`, `failed`, `valid`, `complete`, `incomplete`, `written`, `shown`, `mistake`, `infra` | read as other |
| `result` | `pass`, `fail`, `no result`, `baseline failed` | read as other |
| `outcome` | `answered`, `crashed`, `timed out`, `refused call`, `budget reached`, `not reserved`, `infrastructure error`, `stopped` | read as other |
| `judged` | `pass`, `fail`, `left out` | read as other |
| `kind` | `expect`, `forbid`, `empty`, `crashed`, `timed out`, `refused` | read as other |
| `code` | `refused`, `raised`, `status`, `differs`, `nondeterministic`, `unsavable`, `null`, `too_large`, `binary`, `incomplete_reply`, `secret_changed_shape` | read as other |
| `code` | `model_inside`, `not_finished`, `outside_tool`, `credential`, and `placeholder`, which this version does not produce but reads in documents an earlier version wrote | read as other |
| `code` | In a suggestion: `test_mistake`, `not_agent`, `fault_not_fired`, `fault_not_changed`, `refused_call`, `refused_on_baseline`, `crash_after_fault`, `crash_on_baseline`, `retry_loop` | read as other |
| `code` | In a suggestion: `timeout_after_fault`, `timeout_on_baseline`, `forbid_after_fault`, `expect_after_fault`, `empty_answer`, `rule_on_baseline`, `mock_miss_real`, `mock_miss_refused` | read as other |
| `code` | In a suggestion: `finding_write_without_read`, `finding_repeated_call`, `finding_retry_past_schedule`, `finding_new_call`, `finding_write_after_failed_read` | read as other |
| `rule` | `pattern`, `key_name` | read as other |
| `found_by` | `probe`, `static` | read as other |
| `problem` | `ambiguous`, `nested`, `not_found` | read as other |
| `reason` | `arguments`, `request`, `no_mock`, `unreadable` | read as other |
| `action` | `real`, `refused` in a mock miss; `real`, `mock`, `fault`, `refused` in a line of a run | read as other |
| `change` | `better`, `worse`, `unclear`, `no result`, `new`, `gone` | read as other |
| `stopped_by` | `budget`, `budget_held`, `no_price`, `unknown_tool_type`, `unmetered_tool`, `unseen_tool` | read as other |
| `stopped_by` | `structure`, `ambiguous_label`, `skipped_gate`, `unknown_label`; in a test's document also `interrupted` | read as other |
| `from` | `stamp`, `checkout`, `none` | read as other |

`cli.v1.json` lists the values of the release that ships it, and also takes any other text there, so a reader may check a document against any version 1 copy of the schema.
A field or value it does not list then fits; the reader ignores the field and reads the value as other.
