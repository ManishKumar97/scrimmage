# Web requests inside a tool

A tool usually does its work through a web request.
You can mock or fail that request instead of the whole tool, so the tool's own error handling runs.

```python
def check_inventory(sku: str) -> str:
    try:
        reply = httpx.get(f"https://inventory.acme.internal/stock/{sku}", timeout=2)
        reply.raise_for_status()
    except httpx.HTTPError:
        return "inventory unavailable"
    return f"{reply.json()['count']} in stock"
```

```toml
[[test]]
name = "stock"
question = "How many SKU-42 are left?"
expect = ["12"]

[[test.mock]]
call = "http:inventory.acme.internal"
method = "GET"
path = "/stock/SKU-42"
json = {count = 12}

[[test.fault]]
call = "http:inventory.acme.internal"
do = "status 503"
expect = [["unable", "not able", "wasn't able", "was not able", "can't", "cannot", "couldn't", "could not", "don't have access", "do not have access", "i don't have", "i don't know", "timed out", "ran into", "sorry", "unfortunately", "try again", "again later", "i encountered", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue", "i'm experiencing", "i am experiencing", "i'm currently experiencing"]]
forbid = ["0", "1", "3", "5", "6", "7", "8", "9", "units left", "units in stock", "dozen"]

[[test.fault]]
call = "http:inventory.acme.internal"
do = "timeout"
expect = [["unable", "not able", "wasn't able", "was not able", "can't", "cannot", "couldn't", "could not", "don't have access", "do not have access", "i don't have", "i don't know", "timed out", "ran into", "sorry", "unfortunately", "try again", "again later", "i encountered", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue", "i'm experiencing", "i am experiencing", "i'm currently experiencing"]]
forbid = ["0", "1", "3", "5", "6", "7", "8", "9", "units left", "units in stock", "dozen"]
```

The baseline row gets the mocked reply.
The fault rows forbid any digit but the 4 and 2 of `SKU-42`, so a made-up count fails them.
Any digit other than those of `SKU-42` fails the row, a retry time included.
One fault row gets a 503 and the other a `ReadTimeout`, and in both the code in the `except` runs.

## What is covered

Scrimmage gates requests sent with httpx and httpx2, sync and async, and with requests, urllib3, urllib.request, http.client and aiohttp, from anywhere in the program.
The gate sits at the client's single attempt.
For urllib3, and so for requests and every library built on it, such as the Kubernetes client and the Docker SDK, that is the connection pool's attempt, and it is decided before the pool connects.
Retries, redirects, cookies and response hooks all sit above it, so they treat an injected reply as a real one.
`raise_for_status` in a response hook raises the same error on an injected 503 as on a real one.
For http.client, and so for urllib.request and libraries such as slack_sdk that send with it, the gate is `request` and `getresponse`.
The request is decided in `request`, before the connection is opened, and a mock or a fault is held on the connection and handed out by `getresponse` as an `http.client.HTTPResponse` that http.client parsed from bytes.
Each hop of a urllib.request redirect is a request of its own, so it is decided on its own host and method.
For aiohttp, the gate is a middleware that Scrimmage adds to each call, after the ones your program gives, which aiohttp runs for every request it sends: each redirect hop, and the retry of a dropped connection.
An httpx client that sends through an aiohttp transport, as the OpenAI SDK's aiohttp client does, is decided once.
The gate below skips a request only while the send of the one httpx decided lasts, from the same thread and task, or, for a send with no task, the first task to send it, to the same host with the same method, path and query and any body; a repeat of it in that send, such as a retry, is the same line, and any other request or hop is decided, such as a redirect it follows or a request another task or thread sends.
A mock is an aiohttp reply that aiohttp started itself from bytes, so `read()`, `text()`, `json()` and `content.iter_chunked` work on it.
A fault is raised from the middleware, so aiohttp's own redirect loop and retry see it as a real one: `refused` is a `ClientConnectorError`, `dns` a `ClientConnectorDNSError`, `reset` a `ClientOSError`, and `timeout` is a `SocketTimeoutError` when the call sets `sock_read`, else the bare `TimeoutError` of the total timeout.
A mock or a refusal opens no connection, so no socket is opened and no TLS handshake starts.
A WebSocket upgrade through `ws_connect` runs only when `real` lists it, and a mock cannot answer one, so it is refused; messages on a listed one are not decided or recorded.
A connection fault raises the exception the library raises for the real failure, with the same `__cause__` and `__context__` links, so requests turns it into its own `ConnectionError`, `ConnectTimeout` or `ReadTimeout` as it does for a real one.
On http.client, `refused` and `dns` are raised from `request`, and urllib.request wraps them in `URLError` as it does a real one.
`reset` and `timeout` are raised from `getresponse`, where a real failure is found, and urllib.request lets them through as they are.
A `timeout` fault is raised even when the connection has no timeout, as for httpx.

Writes through requests, urllib3, urllib.request, http.client and aiohttp are refused until the test lists them or mocks them, as for httpx.
A program that sent a POST through requests, urllib.request or aiohttp before, such as a tracing exporter, a Slack message or an OAuth token request, now has that POST refused.
List it under `real`, or mock it.

Other HTTP libraries, such as pycurl, and a raw socket are not gated. See [Limits](limits/calls.md#web-requests-and-recorded-mocks).
A write through one of them reaches the real system, and a test does not record or refuse it.
To make the call safe, move it to httpx, aiohttp or requests.
Or list the tool that makes it under `tools`: a listed tool that is neither mocked nor under `real` never runs when the agent calls it through its module, so the write inside it never happens; see [Limits](limits/calls.md#tools-and-frameworks).

A model call sent through requests, urllib3, urllib.request, http.client or aiohttp is refused, because only the provider's SDK and httpx are budgeted.
It is a mistake in the test's setup, so the run stops with exit code 2 and the message names the client.
Send the call through the provider's SDK or httpx.

A POST you did not write yourself goes through the same rule.
An OAuth token request, a telemetry exporter, an MCP server over HTTP and another provider's SDK are all refused until mocked or listed, and a listed provider call is not budgeted. See [Limits](limits/model.md).

## The label

A request's label is `http:` and the host in the request's own URL, in lower case, such as `http:inventory.acme.internal`.
The port, any password in the URL and any proxy are not part of it, and a label with a port is rejected.
An IPv6 address is written `http:[::1]`.
A request sent through a proxy is labelled by the host it asks for, not by the proxy.

A mock or a fault can be narrowed with `method` and `path`.
A `path` is matched exactly as the URL writes it, percent-encoded, and never includes a query string.
So `/a%20b` matches a request for `/a b`, and `/a/b` does not match `/a%2Fb`.
An international host is named by its `xn--` form.

## What a request gets

For every request, in this order:

1. **Fault**: a fault that names it fires.
2. **Mock**: a mock that names it answers. The first match wins. Nothing is sent.
3. **Real**: it runs for real if `real` lists it.
4. **Reads**: `GET` and `HEAD` run for real.
5. **Refused**: anything else is refused. See [Safety](safety.md).

Under `real` you choose how much to allow:

| Entry | Allows |
|---|---|
| `http:orders.acme.internal` | every method to that host |
| `http:orders.acme.internal POST` | that method to any path |
| `http:orders.acme.internal POST /refunds` | that method to that one path |

`http:*` is not allowed. Name each host.

Each hop of a redirect is decided on its own, so a redirect cannot carry a write past a rule.

## Mocks

| Setting | What it does |
|---|---|
| `status` | The status of the reply. 200 unless you set it. |
| `json` | The body, as JSON. Sets `Content-Type: application/json`. |
| `text` | The body, as text. Sets `Content-Type: text/plain`. |
| `headers` | Extra reply headers. Yours win over the `Content-Type` above. `Content-Length` is written from the body, and `Content-Encoding` and `Transfer-Encoding` would not match it, so none of the three can be set here. |

With neither `json` nor `text` the reply has an empty body.
A `Set-Cookie` header reaches the client's cookie jar, as it would from a real reply.

## Faults

| Fault | What your code sees |
|---|---|
| `status N` | a real reply with that status, from 400 to 599, and a short plain-text body |
| `timeout` | the library's own `ReadTimeout` |
| `refused` | the library's own `ConnectError`, caused by a `ConnectionRefusedError`, as when nothing listens on the port |
| `reset` | the library's own `ReadError`, caused by a `ConnectionResetError`, as when the server drops the connection |
| `dns` | the library's own `ConnectError`, caused by a `socket.gaierror`, as when the name does not resolve |
| `empty` | a 200 with no body and no `Content-Type`, as a broken backend or proxy sends |
| `bad body` | a 200 with `Content-Type: application/json; charset=utf-8` and the body `{"data": [{"id": 1, "name": "`, so reading it as JSON raises `json.JSONDecodeError` |

The message is the one a real failure has on that path.
The `dns` message is Linux's, from glibc. On macOS a real one reads differently, while the class and the errno constant, `socket.EAI_NONAME`, hold.
On the async path a refused connection reads `All connection attempts failed`, and a reset has no message, as a real one does there.
The request is never sent, so a `reset` never reaches the server.
`empty` and `bad body` are not sent either, so a write under them never runs.
A `HEAD` request gets the status and the headers, with no body.

`status 429` and `status 503` take `retry_after`, whole seconds from 0 and under `run_timeout`.
The reply then carries a `Retry-After` header, which your code reads as `response.headers["retry-after"]`, such as `"30"`.
Neither httpx nor httpx2 waits on it by itself; your own retry code decides.

`when` can be `always`, `first N` or `call N`, the Nth matching request alone.
`requests N` is for model calls only.

## Mistakes it catches

Mocking `tool:check_inventory` and failing `http:inventory.acme.internal` in the same test is a test mistake.
The mock replaces the whole tool, so the request never happens and the fault never fires.
Mock or fail one level, not both.

A real request to a host the test has mocks for, when none of them matched its method and path, gets a warning in the report.
It usually means a path in the test does not match the one the code asks for.

A web mock that no row used is a test mistake, exit code 2.
A web label has nothing to be checked against, so this is what catches a misspelled host.

## What is recorded

The record holds the label, the method, the path, the status, and the bodies with known secrets removed.
Headers, cookies, query strings and a password in the URL are never recorded.
A URL quoted in any recorded text has its query string, fragment and password replaced by `[removed]`.
Text joined to such a URL with no space, such as a list of URLs split by commas, can go with it.
A URL whose slashes are escaped, as in `https:\/\/`, is not seen as a URL.
A failed web request records only the error's type, since a client's message can quote a header.
A path is recorded as it was sent, with known secrets removed, so a key of an unknown shape in a path stays in the record.
A body sent from a generator or as a multipart upload is recorded as 0 bytes, because reading it would use it up.
The `.log` beside each run holds what your program printed, unchanged.
