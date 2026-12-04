# An agent inside a web service

Many agents answer inside a web service, one request per question, beside every other request the service serves.
Scrimmage can test such an agent where it runs: each run of a test is one `POST` to the service.
This version covers ASGI services under uvicorn, such as FastAPI and Starlette apps.
A worked example is [the function agent behind FastAPI](../examples/service-agent.md).

## Let Scrimmage start the service

Four lines in `scrimmage.toml` name the command that starts the service, its address, the body of each run and where the answer is in the reply:

```toml
[agent]
start   = "uvicorn shop.service:app --port {port} --loop asyncio"
service = "http://127.0.0.1:{port}/chat"
body    = {message = "{question}"}
answer  = "reply"
```

`tools`, `real` and each `[[test]]` come from the rest of the file, as for any agent; see [Configuration](../configuration.md).
[The agent table](../reference/config/agent.md) has every key.
[The service keys](../reference/config/service.md) has every setting that goes with `service`, and [Placeholders](../reference/config/placeholders.md) has `{question}`, `{session}`, `{port}` and `${NAME}`.

Then one command runs the test:

```bash
scrimmage test scrimmage.toml
```

What happens:

1. Scrimmage picks a free port on `127.0.0.1` and fills it in where the file writes `{port}`.
2. It writes a new token to a mode `600` file, in a mode `700` folder it makes in the temporary folder.
3. It starts the command in `start` through `scrimmage-run`, in the folder of the file, with `SCRIMMAGE_SERVICE=1`, the token file, its control server's address, and `SCRIMMAGE_TOOLS` and `SCRIMMAGE_ALLOW_IMPORTS` built from the file.
   Every other `SCRIMMAGE_` variable of your shell is left out, so a value from another test never reaches the copy.
4. It sends [the probe](../reference/service-protocol.md#before-the-first-run) until a gated process of the copy answers, for up to 30 seconds, or `ready_timeout`.
5. It runs the test.
6. It stops the copy: SIGTERM to every process of it, workers included, then SIGKILL to any left after 5 seconds.
   Then it deletes the token's folder.

You make no token file, set no variable and start nothing in the background.
`--loop asyncio` is needed on Python 3.11 when uvloop is installed, as below.
Use `127.0.0.1` as the host: uvicorn listens there by default, and `localhost` can name `::1` first.
The rules for `start` and `{port}` are in [Placeholders and service settings](../reference/config/placeholders.md#a-service-scrimmage-starts).

The copy's standard output and standard error go to one file, `service.log`, in the test's records folder.
It has mode `600`, and each value `${NAME}` filled in is removed from it when the copy stops.

| When | What the test does |
|---|---|
| The copy exits before it is ready | exit 3, with its exit code, its last 20 lines and the path of `service.log` |
| It does not answer the probe in 30 seconds, or `ready_timeout` | exit 3, with its last lines; the copy is stopped |
| It exits during the test | the run whose request failed is an infrastructure error, no further run is sent, and the test stops with exit 3 and the copy's last lines |
| The test ends, or Ctrl-C or SIGTERM stops it | the copy is stopped; its exit code is not judged |
| The runner is killed with SIGKILL | on Linux, the program `start` names and uvicorn's workers under it are killed with it; any other program the copy started keeps running |

On Ctrl-C or SIGTERM the copy is stopped at once, so a run waiting on its reply ends then, not at `run_timeout`.

Another process can take the port in the moment before the copy binds it.
If the copy then exits before it is ready, and its log says that port is in use, or names no address while another process holds that port, Scrimmage starts it again on a new port, up to 3 starts in all, and prints a line for each new start.
A service that takes longer than 30 seconds to start needs a longer wait: set `ready_timeout` in `[agent]`, in seconds, above 0 and up to 600.

`scrimmage check --service` starts and stops a copy the same way, and sends no run; see [scrimmage check --service](../reference/cli/scrimmage-check.md#probe-a-service).

## Attach to a service you started

For a service you start yourself, or one someone else started, leave `start` out, and give the port in `service` as digits.
This is the path for a service in a container or a pod.
The service and the runner share two things: a token, in a file only you can read, and the address of the runner's control server.

```bash
python -c "import secrets; print(secrets.token_hex(32))" > .scrimmage-token
chmod 600 .scrimmage-token
export SCRIMMAGE_TOKEN_FILE=$PWD/.scrimmage-token SCRIMMAGE_CONTROL_URL=http://127.0.0.1:8766
SCRIMMAGE_SERVICE=1 SCRIMMAGE_TOOLS=shop.tools:get_order SCRIMMAGE_ALLOW_IMPORTS=shop. \
  scrimmage-run uvicorn shop.service:app --port 8765 --loop asyncio
```

`--loop asyncio` is needed on Python 3.11 when uvloop is installed, as `uvicorn[standard]` installs it: on 3.11 Scrimmage cannot watch uvloop's tasks, so the service stops at its start and says so.
From Python 3.12 it can be left out.

Three variables switch Scrimmage on in the service:

| Variable | What it holds |
|---|---|
| `SCRIMMAGE_SERVICE` | `1`: Scrimmage runs in service mode. Without it, a token file alone stops the service with a message naming `SCRIMMAGE_SERVICE=1`. |
| `SCRIMMAGE_TOKEN_FILE` | The path of the token file: a plain file you own, mode `600`, or a Kubernetes Secret volume file (see [the token in a pod](kubernetes-secrets.md#the-token-and-the-key-in-a-kubernetes-pod)), with a token of 32 characters or more. Any other mode stops the service. |
| `SCRIMMAGE_CONTROL_URL` | The runner's control server: `http://127.0.0.1:port` when the runner is on this machine, or `https://host:port` for a runner the service reaches over a network. `http://` on any other host stops the service. |

An `https://` control address also needs one more variable:

| Variable | What it holds |
|---|---|
| `SCRIMMAGE_CONTROL_CA` | The authority to trust: a PEM file with exactly one certificate, the `ca.pem` that `scrimmage cert` writes. A file of several certificates, such as a system bundle, stops the service. |

Two more name what the gates swap, and `scrimmage check` prints both, built from your file:

| Variable | What it holds |
|---|---|
| `SCRIMMAGE_TOOLS` | The tools under `[agent] tools`, comma-separated, as the file lists them. |
| `SCRIMMAGE_ALLOW_IMPORTS` | The packages a plan may import a mock's type or a fault's exception from. |

`SCRIMMAGE_TOKEN` must not be set in a service's environment: the service stops and says to use the file, so no process environment holds the token.
`scrimmage-run` keeps its usual meaning: it puts Scrimmage's startup file first, then becomes uvicorn.
Each process that loads the app prints `scrimmage: active in service mode (pid N)` once, and then serves as it always does.
That process then removes `SCRIMMAGE_TOKEN_FILE` from its own environment, so a program it starts never learns where the token is.

The runner reads the same two variables, `SCRIMMAGE_TOKEN_FILE` and `SCRIMMAGE_CONTROL_URL`, from its own environment, and listens on that address for the length of the test.
With `control` in the file, it listens on that address instead and needs no `SCRIMMAGE_CONTROL_URL`.
If the address cannot be bound, the test stops with exit 3.

### Start it without `scrimmage-run`

A start line that cannot be changed, such as a manifest's `command`, can set the same folder on `PYTHONPATH` itself.
`scrimmage path` prints it, and a team reads it once from its own image:

```bash
docker run --rm acme/agent:test scrimmage path
```

```yaml
command: ["uvicorn", "acme.service:app", "--host", "0.0.0.0", "--port", "8000"]
env:
  - name: PYTHONPATH
    value: /usr/local/lib/python3.12/site-packages/scrimmage/_boot   # first, then any of your own
  - name: SCRIMMAGE_SERVICE
    value: "1"
```

The path belongs to the image: it changes with the Python version and the install, so read it again after either changes.
A wrong or stale path, or a folder of your own put first with its own `sitecustomize.py`, starts the service with no gates.
The probe then gets no report, and the test stops with exit 3.

## What happens before and during a run

The runner checks the service before it sends a run, and gates each request.
[The service protocol](../reference/service-protocol.md) has the probe, the version rule, the clock, the ping to the control server, the setup request, the header of each run and every `503` the gate answers with.

## In Docker Compose

A service in a container cannot reach a runner on `127.0.0.1`, so the runner listens on an address the container can reach, and the control channel runs over TLS.
[A service in Docker Compose](docker.md) has the settings, the Compose file, the commands and what crosses the network.

## In a Kubernetes cluster

In a cluster, the runner runs as a Job and the service as a Deployment, with the token and the control key as files from Secret volumes.
[A service in Kubernetes](kubernetes.md) has every manifest, the commands and how to read the result.
[Secrets and the certificate in Kubernetes](kubernetes-secrets.md) has the Secret files and the certificate.

## Workers

`uvicorn --workers N` works as it does without Scrimmage: each worker loads the app, prints its own active line, and serves runs and plain requests.
The supervisor loads no app and says nothing.
gunicorn's workers, `UvicornWorker` included, are forks of one process and have none of Scrimmage's threads, so each stops at its first request and says so.
Which worker takes a run is up to the kernel, and a run's lines always carry the process that served it.

With `start`, `--workers N` in the command works the same way.
Every worker is in the copy's process group, so the stop at the end of the test reaches each of them.
On Linux the program `start` names asks to be killed when the runner dies, and each of uvicorn's workers asks the same of its supervisor.
So when `start` runs uvicorn itself, a runner killed with SIGKILL leaves no worker serving the port.
A wrapper such as `sh serve.sh` is the program `start` names, so only the wrapper goes: uvicorn under it, its workers and anything else it started keep running.
Set `parallel` to the number of workers or less.
How busy a process is, and when runs wait on the control server, is on [Control slots](../reference/service-protocol.md#control-slots).

## Work outside any request

Code that runs outside any request, such as a startup job, a lazy worker thread or a thread a plain request left running, cannot be told from a run's own while a run is open.
While a run is open, such code follows the outside rules: a read or a model call runs, and a write is refused unless `background_real` lists it.
Either way every open run is told, and ends as an infrastructure error, since the call could have been its own.
A call `background_real` lets through is told too, and ends nothing.
The setup request lists each such call it saw with the entry to add.
See [Limits](../limits/agents.md#an-agent-inside-a-web-service) for the cost of this rule.

## What is not covered

- `https` service addresses, a certificate rotated while a test runs, a proxy that ends TLS between the service and the runner, and a second runner against the same service at once.
- A streamed reply, a WebSocket, several turns per run, and a service that answers 202 and finishes elsewhere.
- WSGI services, Flask, Django and gunicorn, queue workers, and hypercorn.
- `scrimmage record` and `scrimmage init --probe`, which stop with exit 2: record or probe the same agent as a function.
- A Python child joining a service run: every process start in a run is refused unless `real` lists its program. See [Safety](../safety.md#an-agent-inside-a-web-service).
- An MCP server over stdio started inside a request: its start is a process start, so it needs `process:<command>` under `real`, such as `process:npx`. A server started at the service's startup needs nothing; its tool calls are gated either way.

[Limits](../limits/agents.md#an-agent-inside-a-web-service) lists the rest.
