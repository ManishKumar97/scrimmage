# Findings

A finding is a heuristic over a run's record, and it never changes a row's result, a run's verdict or the exit code.
[Findings are heuristics](../concepts/results.md#findings-are-heuristics) says what that means.

```text
finding (a heuristic): refund-late-order fault 1: a call the baseline runs never made: tool:refund_order; 2 runs: run-5c1e0a9b7d21, run-e04f6b3a1c88
```

There is one line per kind per row, naming the calls, how many runs, and up to two run names.
It holds call labels and counts, never an argument or a result.

## The kinds

Each kind says what the record holds and when it is checked.

### `write_without_read`

A call in `writes` that ran, was mocked or raised with no call in `reads` that succeeded before it, in the same process.
Arguments are not compared, so the read may be of another thing.
It is checked when `writes` and `reads` are both set, on every row.

### `repeated_call`

The same call, with the same arguments, in the same process, 3 or more times.
A model request is left out, as its body grows every turn, and so is a refused call.
The faulted call is left out of it when `retry_past_schedule` is found in the same run, so one retry loop is told once.
It is checked on every row.

### `retry_past_schedule`

After a fault with `first N` or `call N` stopped failing a call and one call succeeded, 2 or more further calls with the same arguments.
Under `always`, 3 or more calls with the same arguments after the first failure, which is a retry loop.
A model request is left out.
It is checked on a fault row whose fault makes a tool, MCP or web call fail, and not on a baseline.

### `write_after_failed_read`

A call in `writes` that started after the fault failed a call, in the same process, with no later successful call of the same label, issued after a model call that saw the failure, between.
It says which rule linked the two, `data` or `time`.
See [A write after a failed read](write-check.md).
It is checked when `writes` is set and the fault makes a tool, MCP or web call fail, on a fault row that does not set `allow_writes = true`.

### `new_call`

A tool, MCP, web or process call that no baseline run of the test made.
A web call is compared by host and method, so another page on the same host is not new.
A refused call counts, because the agent chose it.
A model call is left out.
It is checked on a fault row, when the test's baseline had at least one judged run and every judged baseline run was read whole.

A `new_call` is expected under a fault: an agent that cannot read one way falls back to other reads, and those are calls the baseline never made.
It is noisier with few baseline runs, as a call the baseline made in only some runs may be missing from a small baseline; on a tau2-bench airline test it fired on 9 of 10 fault runs against 2 baseline runs (see [tau2-bench airline](../real-runs/tau-bench.md)).
Read it as a list of what the agent did differently, not as a fault in the agent.

## What is not read

A run that was left out of the rate is not read for findings, as for [a write after a failed read](write-check.md).
A run whose record is not whole is not read either, as a dropped line could be the very read or write; a note says so.
A call a scorer made inside [`evaluator`](evaluator.md) is not read.
`writes` and `reads` are your own lists; see [The agent table](config/agent.md#tools-and-calls).

## Where findings are kept

Each run's summary line holds `findings` for every kind but `new_call`: the kind, the text, the calls it names and the `seq` and `proc` of the lines it read.
`scrimmage show` marks those lines in the timeline and gives each a suggestion.
A `new_call` is found when the rows are compared, so `show` marks it from the test's `result.json`.
With `--compare`, a finding that appears or goes between two tests is noted, and changes no `change` or result.

