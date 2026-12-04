# Concepts

An agent asks a model what to do, calls tools, and asks again until it has an answer.
In a normal test every tool answers, so you never see what the agent does when one fails.
Scrimmage makes those failures happen on purpose, inside your agent's own Python process.
It needs no change to the agent's code, as long as the agent looks each tool up on its module when it calls it.
See [A function agent](examples/function-agent.md).
Then it checks the answer against rules you write.

## What it covers

- An agent that is a Python function, with its own loop or on LangGraph, or a Python script and the child processes it starts.
- Its own Python tools, tools on MCP servers, and the web requests inside them.
- OpenAI and Anthropic model calls, and gateways that speak either format, with a spending limit for each test.
- Rules on the answer, and a pass rate for each row.

What it does not do yet is on the [Limits](limits.md) page.

## The pages

These pages explain the ideas behind Scrimmage.
Each one explains an idea and links to the reference page that lists its details.

- [Tests, rows and runs](concepts/tests.md): how one test becomes a baseline row and a fault row for each fault, and how a row passes.
- [Calls and the gate](concepts/calls.md): how Scrimmage decides whether a call gets a fault, a mock, the real thing or a refusal.
- [How a run is judged](concepts/judging.md): why you write the word lists, how a run counts, and when a report says wrong.
- [The budget and the hold](concepts/budget.md): how a test limits what its model calls may cost.
- [Results, records and findings](concepts/results.md): what a test prints and writes, and why a finding is a heuristic.
- [How it works](how-it-works.md): the runner, the SDK, and what happens in one run, step by step.
