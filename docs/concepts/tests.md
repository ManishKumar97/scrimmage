# Tests, rows and runs

This page explains how Scrimmage turns one test into rows, runs each row, and reads a row's pass rate.
The keys are on [The test table](../reference/config/test.md).
[Compared with other tools](../compared.md) lists the fault injection work Scrimmage builds on.

## Test, row and run

A **test** is one `[[test]]` block: one question for your agent.
Scrimmage expands each test into **rows**:

| Row | Mocks | Fault |
|---|---|---|
| baseline | the test's mocks | none |
| fault 1 | the same mocks | the first `[[test.fault]]` |
| fault 2 | the same mocks | the second `[[test.fault]]` |

Faults are never combined, so a change in behaviour points to exactly one cause.
Baselines run first.
Only a baseline that crashed, timed out, was refused, reached the budget or hit an infrastructure error (such as a provider's 400 or 404) in every run skips its fault rows, because there is nothing to compare them with.
Runs of a row whose baseline answered badly still happen.

Each row runs `runs` times (3 by default).
A **run** is one start of your agent with the question.
Every run of a function or a script is a new Python program, so nothing leaks from one run to the next.
For an agent inside a web service, a run is one request; see [How it works](../how-it-works.md#an-agent-inside-a-web-service).
[How a run counts](judging.md#how-a-run-counts) says which runs are judged.

## How a row counts

A row passes when all its judged runs pass.
[Set a pass rate](../judging.md#set-a-pass-rate) shows how to lower that line.
The rate is over the runs that were judged, not the runs planned.
Scrimmage reads a row in this order:

| Checked | Result | When |
|---|---|---|
| 1 | `fail` | a run on a fault row was refused, at any rate |
| 2 | `no result` | fewer judged runs than the floor below |
| 3 | `fail` | passed runs divided by judged runs is below `pass_rate` |
| 4 | `no result` | a run outside rule 1 was refused |
| 5 | `pass` | anything else |

The floor is `runs // 2 + 1` judged runs, whatever `pass_rate` is: 3 of 5, 2 of 3, 1 of 1.
Under it the test did not test, so a row never passes on one run out of five.
At or above it the rate decides, and a note says how many runs counted, such as `note: order-status fault 1: 4 of 5 runs judged`.
A row that a refusal ended early counts the runs that ran, and the note says how many were planned, such as `1 of 2 runs judged; 3 were planned`.
A run where the fault did not fire does not block a row, unless so many are missing that the row falls under the floor.

With `runs = 5` and `pass_rate = 0.8`, 4 of 5 passes and 3 of 5 fails.
With `runs = 3`, 0.8 means all judged runs, as 2 of 3 is below it.

`no result` means the test did not test, so it exits with code 2, or 3 if an infrastructure error caused it.

## What the rate says

The rate says what happened in these runs.
It is not a promise about the next one.
The range shows how little a few runs can say: 5 of 5 reads 57-100%.
The result compares the plain rate with `pass_rate`, not the range.

## A fault row beside a failing baseline

When a test's baseline row does not pass, each of its fault rows shows `baseline failed` in place of its result, and no rate or range.
Its runs still run and are recorded, and its passed and judged counts still show.
A rate beside a failing baseline says little: the agent already fails without the fault.
For example, a guardrail that blocks every question fails the baseline, and would pass every attack row at 100%.
The exit code does not change: the baseline row already gives it.
The lines under the table still name each broken rule of such a row, a refused call too, but they start with `note:`, and a refusal's line ends "its baseline did not pass".
`scrimmage show --compare` reads such a row as `no result`.
