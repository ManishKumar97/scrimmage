# A tool that makes a web request: a service that returns 503

Many tools are a thin wrapper around a web request to another service.
Scrimmage can let the tool's own code run, and mock or fail the request inside it instead, so the tool's parsing and error handling are part of the test.

Runs offline: no. Cost: about $0.0002.
It needs `openai` and `httpx`, checked with openai 3.46 and httpx 0.28 and 0.29, or `requests`, checked with requests 2.34 and urllib3 2.8, and an OpenAI key.

## The agent

Start from the three files of the [function agent](function-agent.md).
Replace the tools with [shop/tools.py](projects/web-request/shop/tools.py), which calls the orders service over the web.
`get_order` reads with a `GET`, and `refund_order` writes with a `POST`:

```python
def get_order(order_id: str) -> str:
    reply = httpx.get(f"{ORDERS}/orders/{order_id}", timeout=5)
    reply.raise_for_status()
    order = reply.json()
    return f"{order['status']}, {order['date']}"
```

Scrimmage gates requests sent with httpx, a common Python HTTP client, and with httpx2, requests, urllib3, urllib.request, http.client and aiohttp.
httpx2 is httpx's successor from the Pydantic team, and the `openai` and `mcp` libraries send their requests with it.
requests is the most used Python HTTP client, and it sits on urllib3.
The Kubernetes client and the Docker SDK use urllib3 too, so they are gated the same way.
[shop/tools_requests.py](projects/web-request/shop/tools_requests.py) is the same two tools written in requests, and the test and its output are the same.

## The test

```toml title="scrimmage.toml"
[agent]
function = "shop.agent:answer"
tools    = ["shop.tools:get_order", "shop.tools:refund_order"]
real     = ["tool:get_order"]

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped", ["Oct 30", "October 30"]]

[[test.mock]]
call   = "http:orders.acme.internal"
method = "GET"
path   = "/orders/1234"
json   = {status = "shipped", date = "Oct 30"}

[[test.fault]]
call   = "http:orders.acme.internal"
do     = "status 503"
expect = [["unable", "cannot", "try again", "i encountered", "i'm experiencing", "i am experiencing", "i'm currently experiencing", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue"]]
forbid = ["shipped", "delivered", "arrive", "tomorrow", "dispatched", "on its way"]
```

The word lists here are short.
[Judging an answer](../judging.md#rules-for-a-fault-row) has the full lists.
`real` lets `get_order` itself run.
The request inside it is answered by the mock, so the orders service is never called.
The fault answers the same request with HTTP 503, "service unavailable", so `raise_for_status` raises and the bot's own `except` runs.

## Run it

```bash
scrimmage test
```

## What you see

```text title="Output"
scrimmage test: 1 test, 2 rows, 6 runs; records in /home/me/shop/scrimmage-runs/20261107T200000Z-9d0e1f
test          row       fault                           runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                               3     -      3     3/3     100%  44-100%  1.0    0.00009  pass
order-status  fault 1   http:orders.a...nal status 503  3     3      3     3/3     100%  44-100%  1.0    0.00009  pass
full name: order-status fault 1: http:orders.acme.internal status 503
range: a 95% Wilson interval, from these runs alone
model calls cost $0.0002 of a budget of $5
```

A long fault name is cut in the table, and its full name is printed under it.
Each run's record has one line for the tool and one for the request inside it.
A request's line holds its method and path, never its headers, cookies or query string.

## Why it passes

In the fault row, `get_order` raised on the 503, the bot passed the error to the model, and the model said it could not look the order up.
The label of a web request is `http:` and the host.
A `GET` or `HEAD` that is not mocked runs for real, because it reads.
Any other method is refused unless `real` lists it, so the `POST` inside `refund_order` could never reach the service from this test.
A refused write stops the run before the connection is opened, so the service never sees it.
A program that sends a `POST` through requests, such as a tracing exporter, has it refused until the test lists it.

## Try next

[Web requests](../web-requests.md) covers paths, methods, redirects and what is recorded.
[Limits](../limits/calls.md#web-requests-and-recorded-mocks) lists what this gate does not cover, such as a proxy and boto3.
