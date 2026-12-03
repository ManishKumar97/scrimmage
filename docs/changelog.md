# Changelog

Releases are listed newest first, each with its version, its date and what changed.

## Unreleased

### Changes to know about first

These changes affect a setup written for 0.1.0.

- A web request that can change data, sent through `requests`, `urllib3`, `urllib.request`, `http.client` or `aiohttp`, is now refused before it is sent, unless the test mocks it or lists it under `[agent] real`.
  In 0.1.0 these five libraries were only reported, so such a request ran for real and the row could still pass.
  Now it stops the test as a test mistake, as an httpx request already did.
  A test that passed on 0.1.0 can stop here: for each write it names, mock it in the test, or add the line it prints to `real` if it is safe to run for real (#260, #262, #263).
- A GET or a HEAD through these libraries still runs, and is now recorded like an httpx call instead of reported.
  A mock or a fault in the test now also answers these requests.
- A model call sent through these libraries, to a provider's API or to a host under `[agent] model_hosts`, is refused with the reason `unbudgeted_client`, because its cost cannot be counted.
  Send it through the provider's SDK or httpx (#260).
- An aiohttp WebSocket connection is refused unless its GET is listed under `real`, because the messages sent on it are not decided, and a mock cannot answer it (#263).
- aiohttp older than 3.12 stops the test when a request is sent through it, as it lacks what the gate needs.
  Importing it alone does nothing (#263).

### Fixed

- A value removed from the records, such as a key filled in from `${NAME}`, is now also removed when it appears in another letter case, or with characters written as `%XX` or `\uXXXX`, as in a URL path or a JSON string.
  Other spellings are not removed; see [Security](security.md).
  In 0.1.0 such a spelling could reach the records (#261).

## 0.1.0 (2026-12-02)

The first public release.

Install it with `pip install scrimmage`, and import it as `scrimmage`.
It needs Python 3.11 or later.

Scrimmage runs on your machine, in your CI or in your cluster, and sends nothing to its authors.
It makes three kinds of connection and no others: to its own control server, to the service address your `scrimmage.toml` names for a web service, and to GitHub when you run `scrimmage prices update`; see [Security](security.md).
What it does not do yet is on the [Limits](limits.md) page.

### Changes to know about first

These changes affect a setup written for 0.1.0rc1 or rc2, or against main before 2 December.

- A listed tool that a module keeps in a container while it loads, such as a registry `REGISTRY["refund_order"] = fn` or a list `TOOLS = [refund_order]`, now stops the test before the agent runs, with the reason `held`.
  Before, the agent could call the real function from the container, past the gate, and the row could still pass.
  Call the tool through its module instead (#246).
- A listed tool that the model asked for, whose answer went back to the model with no call at the gate, now stops the whole test, with the reason `skipped_gate`, `stopped_by` `skipped_gate` in `--json`, and exit 2.
  This catches a tool held on an object, in a `functools.partial` or in a tool object, which the import-time check cannot see.
  The call has already run by then: once in each run that reached it before the stop, and once for each call when a reply asks for it several times; `parallel` defaults to 4 for a function or script agent and 1 for a service, so with the default up to 4 runs can each reach it.
  A real call in a function or script run stopped in flight is cut off where it is.
  A test that used to pass can now stop here (#246).
- A function or script run now refuses any program start that is not listed under `real` as `process:<program>`, as a service run already did.
  An agent whose baseline starts `sh`, `git` or `rg` needs that line (#219).
- A write after a failed read is a heuristic finding.
  It is reported and counted, and it never fails a row or changes the exit code.
  Set `allow_writes = true` on a fault row where writing after the failure is correct (#217, #231).
- The record field `budget.waited_s` is now `budget.waited_ms`, in milliseconds like `ms` and `slowed_ms`.
  A reader of a record made by a release candidate must read the new name; the report still prints the wait in seconds (#245).
- In `record.v1`, `ms` is now a number, not an integer, because times are kept to the microsecond.
  A reader that expected an integer must accept a float (#217).
- Calls the evaluator makes never get a fault.
  `[agent] evaluator` names a scorer that runs in your agent's process, and a fault no longer fires on its calls (#221, #239).
- Results made by 0.1.0rc1 or rc2 have no findings, so `--compare` against them shows no finding change.
- A model call that costs more than its hold is always named in a `warning:` line and in `--json` `over_hold`, where before it could pass quietly (#228).
- A program that makes one model call at a time can no longer pass `max_cost_usd` by several calls (#211).
- A baseline that fails with only infrastructure errors no longer lets its fault rows run and spend money (#199).

### What it tests

- An agent that is a Python function, with its own loop or on LangGraph, a Python script and the child processes it starts, or a web service.
- Its Python tools, the web requests inside them sent with httpx or httpx2, and tools on MCP servers.
- OpenAI model calls, Anthropic's Messages API, and gateways that speak the same formats (#186).
- Tools written with the OpenAI Agents SDK, which can be faulted, mocked and refused.
  Handoffs are recorded as `handoff:<name>` instead of stopping the test (#212, #220).
- LangChain Deep Agents, with a pinned test of the graph shape Deep Agents builds and a frameworks page that shows how to wire one (#216).
- Web requests sent through `requests`, `urllib3`, `urllib.request`, `http.client` or `aiohttp`, which the gate does not cover, are reported by library, host and method in the record, the report, `--json` and `show` (#204).

### What a test can do to each call

- **real:** let it run, when the test allows it.
- **mock:** give a fixed answer, so the real call never happens.
- **fault:** fail it the way a real failure looks, such as a timeout or an HTTP 429.

New and wider faults:

- Status faults are checked against the anthropic library's own retries, and `bad tool args` on a `model:anthropic` row is refused before the run (#189).
- The reply faults `replace`, `garble`, `truncate` and `refuse` work on Claude calls, and `refuse` takes `form = "classifier"` for a classifier-style refusal (#190).
- `unknown tool` works on Anthropic, Chat Completions and Responses, and a row can name the made-up tool with `tool = "..."` (#191).
- `context too long` fires on OpenAI's Responses API with the error OpenAI sends there (#214).
- `replace`, `append` and `empty` work on a LangChain tool that returns a `ToolMessage`, or a `Command` holding one `ToolMessage` (#237).
- A fault never fires on a call the evaluator makes, and its record line carries `fault_skipped: true` when a fault names that call (#239).
- `process:<program>` under `real` lets a function or script run start a named program (#219).

### What it checks

- Rules on the agent's answer and on the calls it made, with a pass rate for each row.
- `[agent] writes` lists the calls that change something.
  A write that starts after a fault failed a call, before a successful retry, is reported as a finding (#217, #231).
- `[agent] reads` turns on four more heuristic findings: a write with no earlier read, the same call three or more times, retries past the fault's schedule, and a call no baseline run made (#225).
- Heuristic findings are labeled as heuristics.
  They appear in the report, in each row's `findings` in `--json`, in `show` with a suggested next step, and in `--compare` when one appears or goes (#225).
- The report is true on retries, on the Responses API and on reads: a retry with the same arguments clears a failed read, a read named under `reads` is no longer counted as a real write, and injected text is looked for in Responses input items (#231, #236).
- `[agent] evaluator = "pkg.mod:function"` marks a benchmark scorer that runs in your agent's process, so no check reads its calls as the agent's.
  It is refused together with `service`, which has no process of the agent's to wrap (#221).
- A failed read is cleared by a same-arguments retry at once, and by a later success of the same label with other arguments once a model call came between, so a successful read of another object also clears it (#236; documented in #245).
- A hidden control character inside a word can no longer hide that word from `forbid` (#206).
- The judging page shows how to guard an `expect` word against its negation (#213).

### Budget and prices

- A spending limit on model calls for each test.
- Model prices ship as a data file, and `scrimmage prices update` fetches the newest one without a new release (#174).
- A gateway's stated cost (OpenRouter's `usage.cost`, LiteLLM's `x-litellm-response-cost`) can raise a call's settled cost, never lower it: the call settles at the larger of that cost and its tokens at your prices (#174).
- `[agent] service_tier` sets the tier a request that names none is held at, and `scrimmage check --json` gives `service_tier` and `price_sources` (#174).
- Prices support long-context rates and service tiers, and the OpenAI table is dated 2026-12-01 (#177, #229).
- Anthropic prices ship for 18 Claude models, so a Claude agent runs on the default budget without prices of its own (#196).
- An Anthropic web search is settled at $0.01 each, from the price file's fees or a model row's `web_search_request` (#186, #196).
- Anthropic code execution is refused with the reason `unmetered_tool`, because its cost cannot be counted, unless the request also offers web search or web fetch of the 20260209 version or later, with which it is free (#186).
- Each provider has its own price section, and a dated model name such as `claude-haiku-4-5-20251001` uses its family's price (#183).
- A call the provider refused before the model ran is settled at $0 and counted as not billed, instead of an estimate (#230).
  This holds only on OpenAI's or Anthropic's own host, for a reply with no usage block and a status that shows nothing was billed: 401, 403, 404, 413, 422, 429, or a 400 whose error is an `invalid_request_error` not about the output (from OpenAI, one that carries an error `code`).
  A gateway's errors, an OpenAI 400 with no code, a 408 and a 5xx stay estimates; see [the budget](budget.md).
- The report names every call that cost more than its hold, and `--json` gives `over_hold` (#228).
- `[agent] max_reply_tokens = N` is an opt-in cap that sets or lowers each model request's output limit to N, so no call can cost more than its hold.
  It changes the request the provider sees, and the default changes nothing (#228).
  When it would lower an Anthropic request's limit to or under its thinking budget, the call is refused before it is sent, with the reason `output_limit` (#228).
- When one call's hold is above the whole budget, the error says so and names the setting that made the hold (#223).
- When money already spent leaves less than one call's hold, the refusal says so, with the spent amount, what is left, the call's hold and the limit.
  It names the setting that made the hold, instead of blaming the run's own held calls.
  A call that paused records the time it waited, and `record.v1` describes `budget.own` and `budget.waited_ms` (#242, #245).
- A managed service's setup call is counted in the printed total and in `cost_usd` (#199).
- A server-side fallback on Anthropic settles each attempt at the speed it ran (#188).

### Records and JSON

- Each call goes into a record on your machine, and `scrimmage show` reads it.
- `record.v1` `ms` is a number with microsecond precision (#217).
- New record fields: `held_usd` and `reservation` tie a late settle to its call, `output_limited` names a call whose output limit Scrimmage set (#228), `evaluator` marks a scorer's lines (#221), `fault_skipped` marks a call a fault skipped (#239), `not_billed` marks a call settled at $0 (#230), and `unpriced_tier` marks a reply on a tier its model's row does not price, settled at the dearest listed rates (#177).
- New `--json` fields: `findings` on each row (#225), `findings_changed` on each `--compare` row (#225), `writes_after_failed_read` and `write_check_skipped` on each run (#217), `over_hold` (#228), `notices` on each test (#204), and `not_billed_calls` (#230).
- New refusal reasons in the record: `program_start` (#219), `unmetered_tool`, with `stopped_by` `unmetered_tool` (#186), `output_limit` (#228), and `held` and `skipped_gate`, with `stopped_by` `skipped_gate` (#246).
- From 0.1.0 on, `record.v1` stays closed: fields are only added, and a record is validated against the schema of the Scrimmage version that wrote it (#245).
- `refuse`'s `form` and `unknown tool`'s `tool` appear in the plan, `--json` and the record line (#190, #191).
- `scrimmage record` no longer drops a refused call from its list when the run stopped before the tool's own line was written (#205).

### init

- `scrimmage init` recognizes an agent that uses the anthropic library and drafts the right host lines for each provider (#192).
- `init` drafts a working setup for agents in a folder that is not a package name, and `init --probe` finds tools behind requests that offer none (#210).
- `init` treats Agents SDK `@function_tool` tools as gated without a `tools` entry, and `init --probe` reports handoffs as gated and drafts a `real` line for each handoff that runs your own code (#220, #223).

### Library watch

- Scheduled jobs test the gated libraries' newest and next releases daily, so a new release shows up as a red scheduled run rather than as a failure on an unrelated change (#215, #222, #233).
- httpx 0.29 is supported (#208), and httpx2 2.17 is inside the tested range (#232).
- A run on a library newer than the tested range writes a `newer_version` notice and keeps going.

### Fixes

- Clearer errors: a typo in a fault word suggests the right one, a missing `scrimmage.toml` points at `scrimmage init`, and a missing API key is named (#199).
- A managed service copy is no longer restarted on a new port when its failure named a different address (#178).
- A notice made after a run's last batch goes to stderr once, instead of being lost (#218).
- A thread that outlives its run no longer prints a false refusal line (#207, #226).

### Docs

- The limits pages say that the runner keeps every record line of a test in memory until the test ends: about 3 KB a line, 114 MB at 30,000 lines and 352 MB at 120,000 lines, as measured (#245).
- The install page says Python 3.11 to 3.14 are tested, and a newer Python installs but is untested (#245).
- The limits and safety pages say what a listed tool held in a container or on an object does, and what the checks cannot see (#246).
- The README and docs front page say up front that data stays on your machine (#172).
- The docs are correct for both OpenAI and Anthropic, and say plainly that a web `GET` or `HEAD` still runs for real (#197).
- Every example page passes on a real model (#201).
- Long pages are split by job, and the navigation is grouped by what you are trying to do (#202).
- New example pages: unknown tool, Anthropic agent, gateway, CI, recording, budget and OpenAI Agents SDK (#194, #209, #220).
- A benchmarks page gives the measured overhead per call and the commit it was measured on (#241).
