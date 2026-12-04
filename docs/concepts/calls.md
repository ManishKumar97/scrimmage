# Calls and the gate

This page explains how Scrimmage decides what each call your agent makes gets.

## Gate

A gate is the code Scrimmage puts in front of one kind of call, so that it can decide what the call gets.
There is a gate on a tool function, on a web request, on an MCP call and on a model call.
There is also a gate on each process your code starts, which refuses a start the test does not allow.
A web service has one more, at its entry, where each request reaches the app.
The gate decides fault, mock, real or refused, does it, and writes a line to the record.
[How it works](../how-it-works.md) follows one call through its gate.
A call that has no gate runs for real; [Limits](../limits.md) lists them.

## What a call can get

A **label** names a call, such as `tool:get_order`.
A mock, a fault and the `real` list all name calls by label.
[Labels](../reference/labels.md) lists every form, and where each is allowed.
Scrimmage does not detect writes.
It decides by the kind of call.

For every call, in this order:

1. **Fault**: if a fault names the call, it fires. Faults win over mocks, because a fault row is the baseline plus one fault.
2. **Mock**: if a mock names the call, the mock's value is returned and the gated tool never runs.
3. **Real**: if the call is listed under `real`, the real tool runs.
4. **Reads**: a web `GET` or `HEAD` runs for real.
5. **Refused**: any other gated call is refused. See [Safety](../safety.md).

A refused call is a result about your agent only on a fault row, as [How a run counts](judging.md#how-a-run-counts) says.
A model call never needs listing under `real` and cannot be mocked: it is real, or a fault.
[Mocks](../reference/config/mock.md) says how a mock's value is built.

## A fault

A **fault** makes one call fail, or come back wrong.
A fault fires on every call it names, unless `when` narrows it.
If the agent never makes that call in a run, the run is **not exercised**: it was really a baseline run, so it is left out of the row's rate.
A row where the fault never fired tested nothing, and is reported as a test mistake.
[Faults](../reference/faults.md) lists every fault, the calls it works on and what the agent sees.
See also [Failing the model](../faults/model.md).
