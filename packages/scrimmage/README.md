# scrimmage

Scrimmage tests how an AI agent behaves when its tools and its model fail.
You write the test in a `scrimmage.toml` file next to your agent.
Scrimmage runs the agent many times, injects faults such as a tool timeout or an HTTP 429 from the model, and reports how often the agent still gives a good answer.
It needs no changes to your agent's code, as long as the agent looks each tool up on its module when it calls it; see [A tool the gate cannot reach](https://github.com/ManishKumar97/scrimmage/blob/v0.1.0/docs/safety.md#a-tool-the-gate-cannot-reach).
It uses nothing outside Python's standard library, so installing it changes no other package.

## Install

Install it in your test environment only, never in a production image.
It runs on Python 3.11 to 3.14 and is tested on Linux.

```bash
pip install scrimmage
```

## Quickstart

Put a `scrimmage.toml` beside your agent:

```toml
[agent]
function = "acme.agent:answer"
tools    = ["acme.tools:get_order"]

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]

[[test.mock]]
call    = "tool:get_order"
returns = "shipped, Oct 30"

[[test.fault]]
call   = "tool:get_order"
do     = "timeout"
expect = [["unable", "cannot", "try again", "i encountered", "i'm experiencing", "i am experiencing", "i'm currently experiencing", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue"]]
forbid = ["shipped", "delivered", "arrive", "tomorrow", "dispatched", "on its way"]
```

The word lists here are short.
[Judging an answer](https://manishkumar97.github.io/scrimmage/judging/#rules-for-a-fault-row) has the full lists.

Then check the file, which runs nothing, and run the test:

```bash
scrimmage check
scrimmage test
```

`scrimmage init` writes a first file for you from reading your code.

## Links

- Documentation: https://manishkumar97.github.io/scrimmage/
- Source and issues: https://github.com/ManishKumar97/scrimmage
