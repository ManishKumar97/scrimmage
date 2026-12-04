# Scrimmage

Scrimmage tests what your AI agent does when the things it depends on fail.

Put this `scrimmage.toml` beside [the function agent](examples/function-agent.md).
`scrimmage check` reads it and runs nothing.
[Judging an answer](judging.md#rules-for-a-fault-row) has the full word lists.

```toml title="scrimmage.toml"
[agent]
function = "shop.agent:answer"
tools    = ["shop.tools:get_order", "shop.tools:refund_order"]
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

```bash
scrimmage test
```

```text title="Output"
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261204T091752Z-f623d2
test          row       fault                   runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                       3     -      3     3/3     100%  44-100%  1.0    0.00009  pass
order-status  fault 1   tool:get_order timeout  3     3      3     3/3     100%  44-100%  1.0    0.00009  pass
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0002 of a budget of $5
```

## What a test can run

A [gated](concepts/calls.md#gate) tool call, MCP tool call or web write other than a `GET` or `HEAD` runs for real only if the test lists it under `real`; a call the test mocks does not run at all.
A web `GET` or `HEAD` runs for real, even when the service changes data on it, so mock a `GET` that writes.
In a service, a write made outside any request runs only if `background_real` lists it.
See [Safety](safety.md) for what is gated, and [Limits](limits/calls.md) for what is not.

## Your data stays on your machine

Scrimmage runs on your machine, in your CI or in your cluster.
Scrimmage has no telemetry and no hosted service, and it sends nothing to its authors.
It makes three kinds of connection, and no others: to its own control server, to the service address your `scrimmage.toml` names for a web service, and to GitHub when you run `scrimmage prices update`, which downloads one public file of model prices.
That command sends a GET request, so GitHub sees your IP address and the `User-Agent` of Python's urllib, and nothing about your agent, your tests or your data.
If `HTTPS_PROXY` is set, the request goes to that proxy, which sees the connection, and not straight to GitHub.
No test run makes that connection, and nothing else in Scrimmage does.
Each statement above is on [Safety](safety.md) or [Security](security.md), which names its test.

## Where to go next

[Will Scrimmage work for your agent?](limits.md), [Install](install.md), the [Quickstart](quickstart.md), [Test your own agent](init.md), the [Examples](examples/index.md), [JSON output](json-output.md), [Compared with other tools](compared.md) and [Real runs](real-runs/index.md).
0.1.0 is on PyPI: `pip install scrimmage`. Apache 2.0.
