# JSON output: the other commands

This page covers `scrimmage check --json`, `scrimmage record --json`, `scrimmage init --json` and `scrimmage show --json`.
Every document starts with the envelope on [the result page](result.md#the-envelope).
`scrimmage test --json` and `--compare` are on [the result page](result.md).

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
| `summary` | What the file holds: `tests`, `rows`, the `runs` a test would start, the `tools` listed, `budget_usd`, `real`, `entry`, `prices`, `service_tier` and `price_sources`. With `--runs N`, `runs` counts what `scrimmage record --runs N` would start: one baseline per test, N times. |
| `real` | In `summary`: the labels under `[agent] real`, as the file writes them. |
| `prices` | In `summary`: each model `[agent.prices]` prices, with its rates in dollars per million tokens, below. |
| `service_tier` | In `summary`: `[agent] service_tier`, the tier a request that names none is held at, or `null`. |
| `price_sources` | In `summary`: where prices come from, in order of authority. Each has a `source`, which is `[agent.prices]`, `scrimmage-runs/prices.toml` or the shipped price file, the `provider` whose section of the file it is, its `as_of` date, and the number of `models` it prices. |
| `entry` | In `summary`: the entry point a test would start, its `kind`, `function` or `command`, and its `value`, the function or the command line. |
| `service` | Only with `scrimmage check --service`, and only when the service answered as a gated one: what it reported. Absent otherwise. |
| `url` | In `service`: the service's address, as the file writes it. |
| `gates` | In `service`: the entry gates installed in the process that answered, such as `asgi`. |
| `pid` | In `service`: the process that answered. |
| `sdk` | In `service`: the version of `scrimmage` in the service. A test runs only when it equals `runner_sdk`. |
| `runner_sdk` | In `service`: the version of `scrimmage` in the command. |
| `python` | In `service`: the service's Python version string. |
| `executable` | In `service`: the service's Python executable. |
| `tools` | In `service`: the tools its gates swap. |
| `tools_match` | In `service`: whether they are exactly the tools the file lists. |
| `control` | In `service`: the service's ping to the control server, as the [startup report](../../schemas.md) holds it. |
| `notices` | In `service`: the notices the service held when it answered. |

For `prices`: each model has its `input`, `output`, `cached_input`, `cache_write_30m`, `cache_write_12h`, `cache_write_5m` and `cache_write_1h` dollars per million tokens, `null` for a rate it does not set, and its `tiers` and its `long` rates, with `above`, if it has any.
For `prices`: Any other model is priced from `scrimmage-runs/prices.toml` if there is one, and from the shipped price file otherwise.
For `prices`: A price of 0 makes that model's calls free against the budget.

For `summary`: `null` when the file does not load.
For `price_sources`: A file with sections for two providers is listed twice.
For `price_sources`: `provider` and `as_of` are `null` for `[agent.prices]`, which is flat.

## scrimmage record --json

```json
{
  "v": 1, "scrimmage": "0.1.0", "command": "record", "exit": 1, "status": "incomplete", "config": "scrimmage.toml",
  "out": "scrimmage.recorded.toml",
  "records": "scrimmage-runs/20261107T101500Z-a1b2c3",
  "cost_usd": 0.0012,
  "budget_usd": 5.0,
  "numbers": {"calls_seen": 4, "calls_written": 3, "runs": 1, "runs_recorded": 1, "argument_sets_seen": 1, "argument_sets_written": 1},
  "tests": [
    {
      "test": "order-status",
      "run": "run-3f9a1c40b2e1",
      "outcome": "answered",
      "runs": [{"run": "run-3f9a1c40b2e1", "outcome": "answered", "calls_seen": 4, "calls_written": 3, "cost_usd": 0.0012}],
      "not_started": 0,
      "written": [
        {"call": "http:inventory.acme.internal", "method": "GET", "path": "/stock/SKU-42", "calls": 1, "removed": []},
        {"call": "tool:get_user", "method": null, "path": null, "calls": 1, "removed": [{"key": "access_token", "rule": "key_name"}]}
      ],
      "kept": [{"call": "tool:refund_order", "mock": 1}],
      "skipped": [{"call": "http:sts.amazonaws.com", "method": "POST", "path": "/", "code": "credential", "calls": 1}],
      "manual": [
        {"call": "tool:get_invoice", "code": "unsavable", "method": null, "path": null, "calls": 1, "message": "returns: a bytes, which a mock cannot hold", "instead": null}
      ],
      "argument_sets": [{"call": "tool:get_user", "seen": 1, "written": 1, "sets": [{"runs": 1, "mock": 2, "code": null}]}]
    }
  ],
  "mistakes": [], "notes": [], "warnings": [{"message": "the mocks hold replies from real systems, which can hold customer data; check them before you commit them"}], "infra": []
}
```

| Field | Meaning |
|---|---|
| `out` | The file written, whole. `null` means nothing was written. The reason is in `mistakes` or `infra`, or, for a record with no mocks that keeps an earlier file, in `notes`, and that alone does not change the exit code, so it can be 0 and `complete`. |
| `records` | The folder that holds this record's run, or `null` when no run started. |
| `cost_usd` | What the model calls cost, in dollars. |
| `budget_usd` | The cost cap the record ran under: `max_cost_usd`, or the lower `--max-cost-usd`. `null` when the budget is off or no run started. |
| `stopped_by` | In a record: the reason a refusal stopped it, such as `budget`, as in `scrimmage test`, or `null`. A stop on the budget writes nothing. |
| `numbers` | `calls_seen`, the real tool, MCP and web calls that no other call made, less the credential requests. `calls_written`, those whose level was written whole. |
| `calls_seen`, `calls_written` | See `numbers`. Over every run of every test. |
| `runs` | In `numbers`: the runs of each test that `--runs` asked for. In a test: one object per run, in the order the runs were submitted, with `run`, `outcome`, `calls_seen`, `calls_written` and `cost_usd`. In a written mock: how many runs saw its key. |
| `runs_recorded` | In `numbers`: the runs whose calls were read, in tests with nothing wrong. |
| `argument_sets_seen`, `argument_sets_written` | In `numbers`: the distinct tool and MCP calls, by label and arguments, that ran for real, and the ones with a mock of their own. |
| `not_started` | In a test: the runs of the number asked for that never started, for any cause. |
| `argument_sets` | In a test: for each tool or MCP label that ran for real, `call`, `seen` (its distinct sets of arguments), `written` (those with a mock) and `sets`. |
| `tests` | One object per test that ran. |
| `test` | The test's name. |
| `run` | The run's name, also its record's name in `records`. |
| `outcome` | How the test's runs ended: `answered` if every run answered, else the outcome of the first run that did not. Its `run` is that run's name, or the first run's. |
| `written` | Each mock written: `call`, `method` and `path` (`null` for a tool or MCP call), `calls` (how many calls this mock stands for) and `removed` (each secret taken out: its `key`, `null` for a pattern match in plain text, and the `rule`, `pattern` or `key_name`). |
| `kept` | Each team mock used: its `call`, and `mock`, its place in the test from 1. |
| `skipped` | Each call skipped, with its `code` (below), `calls`, and `method` and `path` for a web request. |
| `manual` | Each call that could not be written: its `call`, `code` (below), `message`, `calls`, `method` and `path`, and `instead`. |
| `instead` | The mock written in this call's place, such as the mock of the tool that made it, so it needs nothing from you. `null` when you must write it. |
| `mocks_text` | Only when the file's layout could not take the mocks: the mocks, for you to copy in. `out` is then `null`. |

For `argument_sets`: Each set has `runs` (how many runs sent it), `mock` (its place among the output test's mocks from 1, or `null`) and `code` (the code it is listed with, or `null`).
For `argument_sets`: No argument value is in it, as a document reaches CI logs.
For `argument_sets`: The values are in the file's comments and in the text.

The diff is in the text output only: compare `config` with `out` to see it.
With `--runs` above 1, the line the text form prints before the first run, how many runs and what each calls for real, is the first of `notes`, so standard error stays empty.

## scrimmage init --json

```json
{
  "v": 1, "scrimmage": "0.1.0", "command": "init", "exit": 0, "status": "written", "config": "scrimmage.toml",
  "out": "scrimmage.toml",
  "entry": {"kind": "function", "value": "support.agent:answer", "guess": false, "candidates": [{"value": "support.agent:answer", "why": "one argument, named question, in a module that imports openai"}]},
  "probe": {"ran": true, "function": "support.agent:answer", "outcome": "stopped at POST /v1/chat/completions on gateway.acme.internal, refused before it was sent"},
  "numbers": {"tools_offered": 4, "tools_mapped": 4},
  "tools": [{"path": "support.desk:Desk.lookup_ticket", "name": "lookup_ticket", "found_by": "probe"}],
  "adapter_tools": [],
  "unresolved": [],
  "model_hosts": [{"host": "gateway.acme.internal", "provider": "openai", "found_by": "probe"}],
  "mistakes": [], "notes": [{"message": "the probe ran your code up to the first model request that offers tools (passing up to 5 that offer none); ..."}], "warnings": [], "infra": []
}
```

| Field | Meaning |
|---|---|
| `out` | The file written. A non-null value means it was written, whole. `null` means nothing was written, and `mistakes` or `infra` says why. |
| `entry` | The entry point: `kind`, `function` or `command`, its `value`, `guess`, true when init chose it by reading the code and false when `--probe` named it, and every `candidates` item with its `value` and `why`, best first. `null` when none was found. |
| `probe` | `ran`, whether a probe ran, `function`, the function `--probe` named, and `outcome`, what ended it, in words. `{"ran": false, "function": null, "outcome": null}` without `--probe`. |
| `numbers` | `tools_offered`, the names the probe's model request offered, and `tools_mapped`, those written as one path. `null` when no model request offered a tool that could be read. |
| `tools` | Each tool written: its import `path`, the `name` the model sees, and `found_by`. |
| `adapter_tools` | Tools a framework's adapter sees, which need no `tools` list: `name` and `found_by`. |
| `unresolved` | Each name that could not be mapped to one path: `name`, `candidates`, every path it could be, and `problem`. |
| `model_hosts` | Each host to name under `model_hosts`: `host`, `provider` and `found_by`. The built-in hosts of OpenAI and Anthropic are left out. |
| `example` | Only with `scrimmage init --example`: the `folder` written and its `files`, as paths under it, `scrimmage.toml` first. Absent otherwise. `out` is then the `scrimmage.toml` written, and every other field is empty. |

## scrimmage show --json

```json
{
  "v": 1, "scrimmage": "0.1.0", "command": "show", "exit": 0, "status": "shown",
  "config": "scrimmage-runs/20261111T101500Z-a1b2c3",
  "records": "scrimmage-runs/20261111T101500Z-a1b2c3",
  "result": {"v": 1, "command": "test", "rows": ["..."]},
  "runs": [
    {
      "run": "run-3f9a1c40b2e1", "test": "order-status", "row": "fault 1",
      "outcome": "answered", "judged": "fail", "left_out": null,
      "broken": [{"kind": "forbid", "text": "forbid \"Oct 30\" found"}],
      "answer_preview": "Your order shipped on Oct 30.",
      "lines": [
        {"ms": 412, "call": "tool:get_order", "kind": "tool", "action": "fault", "came_back": "TimeoutError: injected (injected)", "depth": 0, "mock_miss": false}
      ],
      "lines_left_out": 0, "log_tail": null,
      "suggestions": [
        {
          "code": "forbid_after_fault",
          "text": "suggestion (a heuristic): the answer holds text the test forbids, after an injected failure in tool:get_order. Scrimmage cannot see where that text came from; look at what your code gives the model when tool:get_order fails.",
          "heuristic": true,
          "evidence": [{"seq": 2, "proc": {"host": "h", "pid": 100, "started": "2026-11-11T10:15:00+00:00"}}]
        }
      ]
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
| `compare` | `null`, or with `--compare` the comparison, below. |

Each run in `runs`:

| Field | Meaning |
|---|---|
| `run`, `test`, `row` | The run, and the test and row its record names. |
| `outcome`, `judged`, `left_out` | As in `run_details`. All `null` when the run's record has no summary line, which a note says. |
| `broken` | The rules the run broke, each with its `kind` and `text`. |
| `answer_preview` | The answer with secrets removed, cut at 200 characters. `null` with no answer. |
| `lines` | The run's calls in the order they started, at most 200. |
| `lines_left_out` | How many more calls the record holds. |
| `log_tail` | For a run that crashed or timed out, the `path` of its log and the last `line` of it, redacted and cut at 200 characters. Otherwise `null`. |
| `suggestions` | Heuristic suggestions, below. Empty for a pass, and when no rule fits. |

Each item in `suggestions`:

| Field | Meaning |
|---|---|
| `code` | A stable name for the rule that fired. Read this, never `text`: the wording can change. |
| `text` | The suggestion in words. It starts `suggestion (a heuristic):`. |
| `heuristic` | Always `true`. A suggestion is a rule over the record, not a finding. |
| `evidence` | What the rule read. A record line is `seq` and `proc`, the line's sequence number and the process that wrote it. `{"summary": true}` means the rule read the run's summary line, such as its outcome, and no one call. |

The main suggestion comes first, then at most one about a mock that missed, then one per kind of [finding](../../judging.md#findings) the run has, as `finding_` and the kind. A finding is read for a run that passed too.
See [Reading a finished test](../../show.md#suggestions).

Each item in `lines`:

| Field | Meaning |
|---|---|
| `ms` | Milliseconds from the run's first call. |
| `call` | The call's label. |
| `kind` | The kind of call, such as `model`, `tool` or `http`. |
| `action` | What the gate did: `real`, `mock`, `fault` or `refused`. |
| `came_back` | The call's error, or the start of its result, with secrets removed, cut at 80 characters. |
| `depth` | 0, or 1 and more for a call made inside another, such as a web request inside a tool. |
| `mock_miss` | `true` when the call had a mock on its label and matched none. |
| `marks` | What the run's record says of this call, as text: a finding that names it, such as `a write after a failed read; a heuristic` or `the same call again; a heuristic`. A finding's mark says it is a heuristic. Empty for most calls. |

Exit 0 is `shown`, whatever the test's own result was.
Exit 2 is `mistake`: no folder, no such run, a bad run id, a folder with no run records, a record or result of a version Scrimmage does not read, or a file it refuses to open because it is a link, another user's, not a plain file or too large.
Exit 3 is `infra`.
`show`'s output can hold customer data from the records; see [Reading a finished test](../../show.md#redaction-and-what-can-still-be-in-the-output).
