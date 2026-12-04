# Results, records and findings

This page explains what a test leaves behind and how to read it.
`scrimmage test` writes one record for each run and one `result.json` for the test, in a folder under `scrimmage-runs/`.
[Reading a finished test](../show.md) opens them.

## The table

`scrimmage test` prints one row for each row of the test:

```text
test          row       fault                   runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                       5     -      5     5/5     100%  57-100%  1.0    0.00030  pass
order-status  fault 1   tool:get_order timeout  5     5      5     3/5     60%   23-88%   2.0    0.00055  fail
range: a 95% Wilson interval, from these runs alone
fail: order-status fault 1: 3/5 passed, pass_rate is 1
  2 runs: forbid "October 30" found: run-4f2a91c07b3e, run-a81c6d20f4e7
```

Each column is one key of a row in [The result](../reference/json/result.md#scrimmage-test-json), with `cost_usd` for `cost`.
`fired` is `-` on a baseline, and `cost` is what the row's model calls cost, in dollars.
`tools` counts tool and MCP tool calls per run, on average.
`rate` is `passed` as a share, and `range` is a 95% Wilson interval for that share.
[What the rate says](tests.md#what-the-rate-says) explains both.
The table fits in 120 columns.
A long test or fault name is cut with `...`, and the lines under the table give it in full.
A line under the table names up to three runs for each rule, so you can open a run's record, `<run>.jsonl`, in the folder on the first line.
For a run that crashed or timed out it gives the path of the run's log.

## How a run ended

| How a run ended | Meaning |
|---|---|
| answered | the agent returned an answer, or a script gave one and exited with code 0 |
| crashed | the agent raised an error or exited with an error, or a script ended with no answer |
| timed out | the run passed `run_timeout` and was stopped |
| refused call | the agent or one of its child processes made a call the test does not allow, or a child on another Python imported a tool under `tools` |
| budget reached | money spent reached the limit, so a model call was refused and the test stopped |
| not reserved | a model call could not fit in the budget, though money spent had not reached the limit: the money left was too little, or calls in flight held it; the test stopped |
| infrastructure error | the record is incomplete, the agent's program or a child never got its plan, no Python claimed the run, or a model call failed by itself with nobody injecting it |
| stopped | another run stopped the whole test while this one was going, so it says nothing about this run |

[How a run counts](judging.md#how-a-run-counts) says what each ending means for the row.

## Records

Every [gated](calls.md#gate) call is written to the run's record, a JSON Lines file in `scrimmage-runs/`.
Each line says which call it was, which process made it, what Scrimmage did (real, mock, fault or refused), a hash, size and short preview of the arguments and result, and any error.
A method's `self` or `cls` is never among the arguments.
A call still going on when the run was stopped has a line whose error is `ScrimmageStopped`.
A model call's line also holds the provider, the model, the status, the retry number, the token counts with the cached input tokens, and the cost; its full request and reply are kept once in a `blobs/` folder next to the record, named by their hash.
A call refused for the budget also holds `budget`: what it could cost, what was spent and held, the limit, and how long it waited, in milliseconds as `waited_ms`.
Each process that joined a run has one line saying what it is: its interpreter, its command line and its parent's process id.
The last line is the run's summary: the answer, how the run ended, whether its fault fired, what the run cost, how it was judged, and the build of Scrimmage that ran it.
The build is the git commit, whether the package source differed from it, and how the commit was learned; [JSON output](../reference/json/result.md#the-build) says what each value means.
A record cut short before its summary has no build, and a record from a release before this field has none.
Records can hold secrets and customer data, so they are readable only by you, and known secret patterns such as API keys are removed.

## Where the result is kept

Each run's summary, the last line of its record, says how that run was judged: `judged` is `pass`, `fail` or `left out`, and `broken_rules` lists what it broke.
A run that could not be checked for a write after a failed read holds `write_check_skipped`, the reason.
A run with [findings](#findings-are-heuristics) holds `findings`, a list of them; a write after a failed read is one of them.
`result.json` holds every row; its fields are in [The result](../reference/json/result.md).

## Findings are heuristics

A finding is a heuristic over a run's record.
It says what the record holds, never that the agent was wrong, because Scrimmage cannot know what a call was for.
A finding is printed under the table and kept, beside the rule lines.
It never changes a row's result, a run's verdict or the exit code.
[Findings](../reference/findings.md) lists the kinds.
