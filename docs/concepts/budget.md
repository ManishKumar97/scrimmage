# The budget and the hold

This page explains how a test limits what its model calls may cost.
The steps to set a budget are on [The budget](../budget.md).

## Budget

Every test has a budget: the most its model calls may cost together, set by `max_cost_usd`.
It is $5 unless you change it, and `"none"` turns it off on purpose.
A fault row can cost far more than the baseline, such as an agent that retries a failing write in a loop.
`run_timeout` ends a looping run, and the budget caps the whole test.

## Hold

Before a model call is sent, Scrimmage sets aside an estimate of the most that call could cost.
That estimate is a **hold**.
When the reply arrives, the real cost replaces the hold, and the hold is given back.
A hold is only as good as the output limit the call states, so a call can cost more than its hold, and the report names it.
[A call can cost more than its hold](../limits/budget.md#the-budget) says what that does to the limit.

## A call that does not fit

A [gated](calls.md#gate) call that does not fit in the money left, with the holds of the calls in flight counted, waits or is refused.
A gated call that spent money alone cannot cover is refused at once, and one that only the holds in the way block waits for them to be given back.
[When calls in flight hold the budget](../budget.md#when-calls-in-flight-hold-the-budget) has the table, how long a call waits and each refusal message.

## Refused for cost

A call refused for cost ends its run as `budget reached` or `not reserved`, and the test stops.
[How a run ended](results.md#how-a-run-ended) says which is which.
Neither is a result about your agent, so both are left out of the rate; see [How a run counts](judging.md#how-a-run-counts).
Each refusal names what the call could cost, what was spent and which calls held the rest, and a `test mistake:` line under the table says why the test stopped.
