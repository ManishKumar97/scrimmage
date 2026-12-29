# Placeholders and service settings

Scrimmage fills in these placeholders for each run or test.

| Placeholder | Where | Filled with |
|---|---|---|
| `{question}` | `command`, and text values in `body` | The question of the test. |
| `{session}` | `body` and `headers` | `scrimmage-` and 16 random hex digits, new for every run. |
| `{port}` | `start` and `service`, when `start` is set | A free port on this machine, new for each test. |

To read a value from the environment, use [`${NAME}`](index.md#values-from-the-environment).

In `body` and `headers`, write `{{` for `{` and `}}` for `}`.
Any other text in braces there is a test mistake, and so is `{question}` in a header.
Everywhere else, braces are kept as written.
A filled-in value is not read again, so a question that holds `{session}` is sent as written.

## Example

```toml
[agent]
start   = "uvicorn acme.service:app --port {port} --loop asyncio"
service = "http://127.0.0.1:{port}/chat"
body    = {message = "{question}", session = "{session}"}
headers = {Authorization = "Bearer ${TEST_TOKEN}"}
answer  = "reply"

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]
```

## An agent inside a web service

`service` is the address of the web service that your agent runs in.
Each run sends one `POST` to it, with `body` as JSON and with your `headers`.

See [An agent inside a web service](../../agents/service.md) for the setup, and [The service keys](service.md) for every key.

## A service Scrimmage starts

With `start`, Scrimmage starts a test copy of your service and stops it when the test ends.
Without `start`, you start the service and write its port in `service`.

| Key | Rules with `start` |
|---|---|
| `start` | Must hold `{port}`. The first word is a program on `PATH`, or a path from the folder of `scrimmage.toml`. |
| `service` | Must hold `{port}` once, as the port. The host must be `127.0.0.1`, `[::1]` or `localhost`, written in the file. |
| `control`, `control_tls` | Not allowed. They are for a service that you start yourself. |

Use `127.0.0.1` as the host, because `localhost` can mean `::1`.

`start` is split into words with no shell, and `${NAME}` is filled in after the split.
The Python flags `-I`, `-S` and `-E` are refused, because the service would run without Scrimmage's protection.
