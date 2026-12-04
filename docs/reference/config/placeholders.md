# Placeholders and service settings

Three placeholders in braces are filled in by Scrimmage: `{question}`, `{session}` and `{port}`.
Each is read in a few keys only.
`${NAME}`, which reads the environment, is read in any text value; see [the file's layout](index.md#values-from-the-environment).

| Placeholder | Read in | Filled with |
|---|---|---|
| `{question}` | `command`, and a text value of `body` | The test's question. A header cannot hold it: a header with `{question}` is a test mistake, exit 2. |
| `{session}` | `body` and `headers` | `scrimmage-` and 16 random hex digits, new for every run, and never the run's name. |
| `{port}` | `start` and `service`, with `start` | A free port on this machine, picked for each test. |

In `body` and `headers`, `{{` is `{` and `}}` is `}`, and any other `{...}` is a test mistake.
Each text is read once, so a question that holds `{session}` reaches the service as written.
Anywhere else braces are kept as written, so a mock's text such as `{"a": {"b": 1}}` is sent as it is.
`command` reads `{question}` with no `{{` and no `{session}`, so `awk '{print $1}'` still works.
A filled-in value is text as it is: a value that holds `{question}` or `${OTHER}` is never read again.

| Written in `body` | Sent |
|---|---|
| `"{question}"` | the question |
| `"id {{x}} {session}"` | `id {x} scrimmage-0f3a...` |
| `"Bearer ${TEST_TOKEN}"` | `Bearer` and the variable's value |
| `"$${HOME}"` | `${HOME}` |
| `"{other}"` | exit 2: not a placeholder |

## An agent inside a web service

`service` names the address of an agent that runs inside a web service, such as a FastAPI app under uvicorn.
Each run is one `POST` to that address, with `body` as JSON and `headers` added.
How to start the service, and what happens before and during each run, is on [An agent inside a web service](../../agents/service.md).
`scrimmage check` prints the two lines the service's environment needs, `SCRIMMAGE_TOOLS` and `SCRIMMAGE_ALLOW_IMPORTS`, built from the file.
`scrimmage record` and `scrimmage init --probe` do not work with a service in this version: record or probe the same agent as a function.
Every key that goes with `service` has its row in [The service keys](service.md).

```toml
[agent]
service = "http://127.0.0.1:8765/chat"
body    = {message = "{question}", session = "{session}"}
answer  = "reply"
headers = {Authorization = "Bearer ${TEST_TOKEN}"}
```

## A service Scrimmage starts

With `start`, Scrimmage starts its own test copy of the service, and stops it when the test ends.
The team starts nothing by hand.

```toml
[agent]
start   = "uvicorn acme.service:app --port {port} --loop asyncio"
service = "http://127.0.0.1:{port}/chat"
body    = {message = "{question}"}
```

`{port}` is filled in the file's own text in `start` and in `service`; a `${NAME}` value that holds `{port}` is sent as written.
There is no `{{` escape for it: in `start`, `{{port}}` is `{`, the port and `}`, and in `service` it is refused.
`start` must hold it at least once, and `service` must hold it once, as its port.
The copy runs on this machine, so the host in `service` must be `127.0.0.1`, `[::1]` or `localhost`, written in the file, not from a `${NAME}` value.
Use `127.0.0.1`: uvicorn listens there by default, and `localhost` can name `::1` first, which costs a refused connection before the client tries `127.0.0.1`.
`control` and `control_tls` are refused beside `start`: they are for a service someone else started, such as one in a container.
Without `start`, `{port}` is not read, and `service` must name a port as digits.

The first word of `start` is a program found on `PATH`, or a path from the folder of this file.
A program it cannot find stops `scrimmage check` with exit 2.
Activate the virtual environment that has it, or write `python -m uvicorn`.
A Python flag such as `-I`, `-S` or `-E` keeps Python from running Scrimmage's startup file, so it stops `scrimmage check` with exit 2 too, as in `command`.
`start` is split into words like `command`, with no shell.
`${NAME}` in `start` is filled in after the split, and each value of 8 characters or more is removed from what is recorded.
