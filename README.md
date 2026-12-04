# Scrimmage

Scrimmage tests what your AI agent does when the things it depends on fail.
It runs your agent many times, makes a tool or the model fail on purpose, and checks the answer against rules you write.

Docs: <https://manishkumar97.github.io/scrimmage/>

0.1.0 is on PyPI: `pip install scrimmage`.

## Your data stays on your machine

Scrimmage runs on your machine, in your CI or in your cluster.
Scrimmage has no telemetry and no hosted service, and it sends nothing to its authors.
It makes three kinds of connection, and no others: to its own control server, to the service address your `scrimmage.toml` names for a web service, and to GitHub when you run `scrimmage prices update`, which downloads one public file of model prices.
That command sends a GET request, so GitHub sees your IP address and the `User-Agent` of Python's urllib, and nothing about your agent, your tests or your data.
If `HTTPS_PROXY` is set, the request goes to that proxy, which sees the connection, and not straight to GitHub.
No test run makes that connection, and nothing else in Scrimmage does.
Each statement above is on [Safety](docs/safety.md) or [Security](docs/security.md), which names its test.

## Install

Python 3.11 to 3.14 are tested; see the [install page](docs/install.md).

```bash
python -m venv .venv
. .venv/bin/activate
pip install scrimmage
```

Then follow the [quickstart](docs/quickstart.md).
The [install page](docs/install.md) has uv, a clone, a wheel and the extras.

## An example

This `scrimmage.toml` mocks a tool, then makes it time out, and checks that the bot says it could not look the order up.
[A function agent](docs/examples/function-agent.md) has the agent, and [Judging an answer](docs/judging.md#rules-for-a-fault-row) has the full word lists.

```toml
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

`scrimmage check` reads the file and runs nothing, and `scrimmage test` runs the agent.
[Safety](docs/safety.md) says what a test can run for real.

## More

Real runs, with every number recountable from files in this repository: <https://manishkumar97.github.io/scrimmage/real-runs/>
To report a security problem, see [SECURITY.md](SECURITY.md).
Scrimmage is licensed under the Apache License 2.0; see [LICENSE](LICENSE).
The docs are also a website, built with MkDocs: `uv run --group docs mkdocs build --strict` writes it to `site/`.
