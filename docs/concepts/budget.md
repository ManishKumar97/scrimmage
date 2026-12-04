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

A [gated](calls.md#gate) call that does not fit in the money left, with the holds of the calls in flight counted, waits or is refused:

| Money spent plus this call | Spent, held and this call | What happens |
|---|---|---|
| over the limit | any | refused at once, as spent money never comes back |
| within the limit | within the limit | the call goes ahead |
| within the limit | over the limit | the call waits for calls in flight to give back what they did not use |

A gated call that is still held out when its wait ends is refused, and the test stops with exit code 2.
[The budget](../budget.md#when-calls-in-flight-hold-the-budget) says how long a call waits.

## Refused for cost

A call refused for cost ends its run as `budget reached` or `not reserved`, and the test stops.
[How a run ended](results.md#how-a-run-ended) says which is which.
Neither is a result about your agent, so both are left out of the rate; see [How a run counts](judging.md#how-a-run-counts).
Each refusal names what the call could cost, what was spent and which calls held the rest.
The `test mistake:` line under the table says why the test stopped, and each message is in [The budget](../budget.md#when-calls-in-flight-hold-the-budget).
