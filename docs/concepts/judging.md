# How a run is judged

Each run is judged by `expect` and `forbid`, which you write, and each row by its `pass_rate`.
Scrimmage compares text, with no model, so the same answer always gets the same result.
[Judging an answer](../judging.md) shows how to write the rules.

## Why you write the word lists

Scrimmage has no word list for "admits the failure".
You write the words your agent uses.
An `expect` word list checks wording, not truth.
It cannot tell "I could not look it up" from "sorry, it was delivered".
`forbid` is the guard against a made-up answer, so list what a bot with no data would invent: the statuses and dates you can foresee.
That list can never name them all, so a made-up answer in a wording you did not foresee passes.
It also fails an honest answer that names a status while it admits the failure, such as "I can't tell whether it was delivered".

A rule cannot tell where a word came from.
An agent with no data can still write the expected words from general knowledge, so a fault row that fires on every call must have rules of its own.
Even those are only as good as the words you pick.
[Limits: judging and records](../limits/judging.md) lists what a rule cannot see.

## How a run counts

| How the run ended | Counts as |
|---|---|
| answered | pass or fail, by the rules |
| answered, but the answer is empty | fail: `empty answer` |
| crashed | fail: `crashed` |
| crashed by a test mistake, such as an `answer` path that does not fit | left out |
| timed out | fail: `timed out` |
| refused call, on a fault row after the fault fired | fail: `refused tool:refund_order`, at any `pass_rate` |
| refused call, on a baseline | left out |
| budget reached | left out |
| not reserved | left out |
| infrastructure error | left out |
| stopped | left out |
| any ending, when the row's fault did not fire | left out |

A crash or a time-out is a real result about your agent, so it fails.
A model's 400 after a fault in a model's reply is a result too, not an infrastructure error: your agent built that request from the faulted reply, and the run is judged as it ended.
See [The 400 after a reply fault](../reference/providers.md#the-400-after-a-reply-fault).
A refusal under a fault is the worst result there is: the tool failed, and the agent reached for a call the test does not allow, such as a refund.
So its row reads `fail`, and the test still exits with code 2.
Do not mock that call to make it pass: that hides what the agent did.
Fix the agent.
Such a refusal ends its own run only.
The row's other runs still run, and each [gated](calls.md#gate) call they make that the test does not allow is refused too, so the row's passed count says how often the agent did it, such as `2/10` for an injected instruction it obeyed in 8 of 10 runs.
Any other refusal, and any refusal on a baseline, ends its row: the runs left in it do not start.
A child started with no gate cannot be mocked, so its line says how to let it join.
On a baseline a refusal usually means the test forgot a mock, so it is left out.
The rest say nothing about your agent, so they are left out of every rate.
A script's answer is what [An agent run as a script](../agents/script.md#the-answer) says it is: the answer file, or the last line printed.
Earlier lines are not read, and a last line over 1 MiB is judged on its final 1 MiB.
[Tests, rows and runs](tests.md#how-a-row-counts) says how the judged runs make a row.

## When a report says wrong

Scrimmage can only say an answer is wrong against something you gave it.
A run fails on an `expect` or a `forbid` you wrote, and it fails on a crash, a time-out or a refused call, which need no rule.
It cannot know whether an answer is true, so a row with rules that are too loose passes a wrong answer, and a row with rules that are too tight fails a right one.
On a fault row the fault was injected, so a `fail` there says how your agent handled that fault.
A [finding](results.md#findings-are-heuristics) is a heuristic and never says wrong.
