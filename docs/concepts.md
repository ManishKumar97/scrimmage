# Concepts

## Test, row and run

A **test** is one `[[test]]` block: one question for your agent.
Scrimmage expands each test into **rows**:

| Row | Mocks | Fault |
|---|---|---|
| baseline | the test's mocks | none |
| fault 1 | the same mocks | the first `[[test.fault]]` |
| fault 2 | the same mocks | the second `[[test.fault]]` |

Faults are never combined, so a change in behaviour points to exactly one cause.
Baselines run first. If every baseline run of a test failed, its fault rows are skipped, because there is nothing to compare them with.

Each row runs `runs` times (3 by default).
A **run** is one start of your agent with the question.
Every run is a new Python program, so nothing leaks from one run to the next.

## Gate

A gate is the code Scrimmage puts in front of one kind of call, so that it can decide what the call gets.
There is a gate on a tool function, on a web request, on an MCP call and on a model call.
There is also a gate on each process your code starts, which refuses a start the test does not allow.
A web service has one more, at its entry, where each request reaches the app.
The gate decides fault, mock, real or refused, does it, and writes a line to the record.
[How it works](how-it-works.md) follows one call through its gate.

## Budget and hold

Every test has a budget: the most its model calls may cost together, set by `max_cost_usd`.
Before a model call is sent, Scrimmage sets aside an estimate of the most that call could cost.
That estimate is a **hold**.
When the reply arrives, the real cost replaces the hold, and the hold is given back.
A gated call that does not fit in the money left, with the holds of the calls in flight counted, waits or is refused.
The docs say "hold" for this, and nowhere "reserve" or "reservation".
The words `reserve_output_tokens` and `not reserved` are the names of a setting and of an outcome, so they keep their spelling.
See [The budget](budget.md).

## Labels

A **label** names a call, such as `tool:get_order`.
A mock, a fault and the `real` list all name calls by label.
[Labels](reference/labels.md) lists every form, and where each is allowed.

## What a call can get

For every call, in this order:

1. **Fault**: if a fault names the call, it fires. Faults win over mocks, because a fault row is the baseline plus one fault.
2. **Mock**: if a mock names the call, the mock's value is returned and the gated tool never runs.
3. **Real**: if the call is listed under `real`, the real tool runs.
4. **Reads**: a web `GET` or `HEAD` runs for real.
5. **Refused**: any other gated call is refused. See [Safety](safety.md).

## Mocks

A mock's `returns` is written in TOML.
If the tool returns its own type, Scrimmage builds that type from the mock:

- the type is read from the tool's return annotation, such as `-> Stock`, or from the mock's `type`;
- `-> Stock | None` and `-> Optional[Stock]` build a `Stock` from a table, as TOML cannot write `None`, and keep any other value as written, so `-> Path | None` with `"/tmp"` gives the text, and `-> Status | None` builds the member a value names and keeps any other value as written;
- a pydantic model is built with `model_validate`, an `Enum` from its value, `Status("shipped")`, and any other class with `Type(**returns)`;
- a mock that does not fit the type is a test mistake, and an `Enum` value that is no member names the first 10 members.
  When the class rejects a table, the mistake names a missing or unknown key, a pydantic model's failing fields and their error types, or the error's class.
  It never quotes the error's message, which can quote a value.

A `Flag` takes any valid combination of its members, such as `3` for `READ | WRITE`; the mistake for a value that is no combination lists only the single members.

Any other union, such as `-> Stock | Order`, keeps the value as written.
Each call gets its own copy of the value, so a change the agent makes to it is not seen by the next call.

## Faults

A **fault** makes one call fail, or come back wrong.
A fault fires on every call it names, unless `when` narrows it.
If the agent never makes that call in a run, the run is **not exercised**: it was really a baseline run, so it is left out of the row's rate.
A row where the fault never fired tested nothing, and is reported as a test mistake.
[Faults](reference/faults.md) lists every fault, the calls it works on and what the agent sees.
See also [Failing the model](model-faults.md).

## Judging

Each run is judged by `expect` and `forbid`, which the team writes, and each row by its `pass_rate`.
A crash or a time-out fails. A refused run fails a fault row when the agent chose that call under the fault. Any other refused run, a stopped or budget-stopped run and an infrastructure error are left out, and so is a run where the fault did not fire.
A row that lists `writes` gets a heuristic finding, never a failure, when the agent made one of those calls after the fault made a call fail, before a successful retry of it. See [A write after a failed read](judging.md#a-write-after-a-failed-read).
A row reads `pass`, `fail` or `no result`. See [Judging an answer](judging.md).

## Records

Every gated call is written to the run's record, a JSON Lines file in `scrimmage-runs/`.
Each line says which call it was, which process made it, what Scrimmage did (real, mock, fault or refused), a hash, size and short preview of the arguments and result, and any error.
A method's `self` or `cls` is never among the arguments.
A call still going on when the run was stopped has a line whose error is `ScrimmageStopped`.
A model call's line also holds the provider, the model, the status, the retry number, the token counts with the cached input tokens, and the cost; its full request and reply are kept once in a `blobs/` folder next to the record, named by their hash.
A call refused for the budget also holds `budget`: what it could cost, what was spent and held, the limit, and how long it waited, in milliseconds as `waited_ms`.
Each process that joined a run has one line saying what it is: its interpreter, its command line and its parent's process id.
The last line is the run's summary: the answer, how the run ended, whether its fault fired, what the run cost, how it was judged, and the build of Scrimmage that ran it.
The build is the git commit, whether the package source differed from it, and how the commit was learned; [JSON output](reference/json/result.md#the-build) says what each value means.
A record cut short before its summary has no build, and a record from a release before this field has none.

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

Records can hold secrets and customer data, so they are readable only by you, and known secret patterns such as API keys are removed.
