# The service keys

These keys go with `service` only.
`{question}`, `{session}` and `{port}` are explained on [Placeholders and service settings](placeholders.md).

| Key | Type | Default | Description |
|---|---|---|---|
| `start` | text | none | With `service`: the command that starts a test copy of the service, such as `"uvicorn shop.service:app --port {port}"`. Scrimmage starts the copy for the test and stops it after. |
| `body` | table, array or text | none | With `service`: the run's body, sent as JSON. A table, an array or a text that holds `{question}` in a text value. |
| `headers` | table of text | empty | With `service`: the run's headers, as a table of text. A value may hold `${NAME}` and `{session}`, never `{question}`. |
| `record_grace_s` | number | 5 | With `service`: how long a run's record stays open after its reply, for calls the service makes after it answers. 0 to 60. |
| `record_wait_s` | number | 10 | With `service`: how much longer the runner waits for a run's last lines after the grace. Above 0, up to 120. |
| `ready_timeout` | number | 30 | With `service`: how long Scrimmage probes the service before the first run, in seconds. Above 0, up to 600. |
| `background_real` | array of text | `[]` | With `service`: calls work outside any request, such as a telemetry exporter, may make for real while a test runs. |
| `control` | text | the loopback address of `SCRIMMAGE_CONTROL_URL` | With `service`: the `ip:port` the runner listens on, for a service in a container to reach, such as `"172.17.0.1:8766"`. An IP address, never a name, because `localhost` can mean `::1`. |
| `control_tls` | table | none | With `service` and `control`: `{cert = "path", key = "path"}`, the certificate chain and private key the control server speaks TLS with, as paths from the folder of this file. `scrimmage cert` makes them. |

For `start`: It is split into words like `command`, with no shell.
For `start`: Must hold `{port}`, the free port Scrimmage picks, and `service` must then hold `{port}` as its port, on `127.0.0.1`, `[::1]` or `localhost`.
For `start`: Not with `control` or `control_tls`, which are for a service someone else started.
For `start`: See [A service Scrimmage starts](placeholders.md#a-service-scrimmage-starts).
For `body`: Required with `service`.
For `ready_timeout`: Raise it for a service that is slow to load.
For `background_real`: A thread a request without a run left running after its call returned is outside any request too; work the request waits for, and its background tasks, are not.
For `background_real`: Outside any request, a process start is a write, listed as `process:<program>`, and so is a multiprocessing send, a process pool's task or a subinterpreter call, listed as `process:multiprocessing`; a pool's own threads and its shutdown are not.
For `background_real`: A request sent to an app in the same process, through httpx's `ASGITransport` or `WSGITransport` or Starlette's `TestClient`, is no write, and the app runs as its caller, so its own writes meet the same rules.
For `background_real`: A request to a `MockTransport`, or to a subclass of those transports, is a write.
For `background_real`: It is never read for a call inside a run, which `real` decides.
For `control`: An address that listens on every interface, such as `0.0.0.0`, is refused.
For `control`: An address that is not loopback needs `control_tls`.
For `control`: See [A service in a container](../../docker.md#a-service-in-a-container).
For `control_tls`: The key must be a plain file you own, mode `600`.
For `control_tls`: A certificate that does not match the key, or is outside its dates, stops the test with exit 2.
For `control_tls`: Allowed on a loopback `control`, so a team can try its certificate on one machine.

`https` is not read for `service`.
Raise `ready_timeout` for a service that is slow to load.
See [A service in a container](../../docker.md#a-service-in-a-container) for `control` and `control_tls`.

## The certificate and key

`control_tls` is a table, `{cert = "path", key = "path"}`, with paths from the folder of this file.
`scrimmage cert` makes the files.

| Key | Type | Default | Description |
|---|---|---|---|
| `cert` | text | none | The certificate chain, a PEM file. Required. |
| `key` | text | none | The private key, a PEM file you own, mode `600`. Required. |

A certificate that does not match the key, or is outside its dates, stops the test with exit 2.
`control_tls` is allowed on a loopback `control`, so a team can try its certificate on one machine.
