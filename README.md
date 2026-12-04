# Scrimmage

Scrimmage finds the silent failures in an AI agent, proves the fix, and stops them from coming back.

Docs: <https://manishkumar97.github.io/scrimmage/>

Scrimmage 0.1.0 is on PyPI: `pip install scrimmage`.

## Your data stays on your machine

Scrimmage runs on your machine, in your CI or in your cluster.
Scrimmage has no telemetry and no hosted service, and it sends nothing to its authors.
It makes three kinds of connection, and no others: to its own control server, to the service address your `scrimmage.toml` names for a web service, and to GitHub when you run `scrimmage prices update`, which downloads one public file of model prices.
That command sends a GET request, so GitHub sees your IP address and the `User-Agent` of Python's urllib, and nothing about your agent, your tests or your data.
If `HTTPS_PROXY` is set, the request goes to that proxy, which sees the connection, and not straight to GitHub.
No test run makes that connection, and nothing else in Scrimmage does.
The control server listens on `127.0.0.1`, or, for a service in a container or a cluster, on the `control` address you set, over TLS.
Each statement above is on [Safety](docs/safety.md) or [Security](docs/security.md), which names its test.

## What a test can run

Your agent's own calls, such as model calls to your provider, go where your agent sends them, or nowhere when a test mocks, faults or refuses a [gated](docs/concepts/calls.md#gate) call.
A gated tool call, MCP tool call or web write other than a `GET` or `HEAD` runs for real only if the test lists it under `real`; a call the test mocks does not run at all.
A web `GET` or `HEAD` runs for real, even when the service changes data on it, so mock a `GET` that writes.
In a service, a write made outside any request runs only if `background_real` lists it.
A listed tool your code also keeps in a module-level dict, list, tuple or set, or one level inside one, stops the test before the agent runs.
One kept on an object or wrapped, such as in a `functools.partial` or a tool object, stops the whole test when the model asked for it and the call did not reach the gate.
By then it has run for real once in each run that reached it: once with `parallel = 1`, in at most N runs with `parallel = N` (4 by default for a function or script agent), and once for each call when a reply calls it several times.
See [Safety](docs/safety.md#a-tool-the-gate-cannot-reach) for what is gated, and [Limits](docs/limits/calls.md#tools-and-frameworks) for the calls and tools neither check finds.
Each statement above is on [Safety](docs/safety.md) or [Security](docs/security.md), which names its test.

## Install

Python 3.11 to 3.14 are tested; see the [install page](docs/install.md).

```bash
python -m venv .venv
. .venv/bin/activate
pip install scrimmage
```

Then follow the [quickstart](docs/quickstart.md).
[Installing Scrimmage](docs/install.md) has uv, a clone, a wheel and the extras.

## Docs

The docs start at [docs/index.md](docs/index.md): install, a quickstart, concepts and every setting.
They are also a website, built with MkDocs: `uv run --group docs mkdocs build --strict` writes it to `site/`.

Real runs, with every number recountable from files in this repository: <https://manishkumar97.github.io/scrimmage/real-runs/>

To report a security problem, see [SECURITY.md](SECURITY.md).

## License

Scrimmage is licensed under the Apache License 2.0; see [LICENSE](LICENSE).
