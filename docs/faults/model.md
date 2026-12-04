# Failing the model

This guide adds one thing to the [quickstart](../quickstart.md) test: the model itself fails.
The spending limit of a test is on [The budget](../budget.md), and the prices it uses are on [Prices](../prices.md).

## Make the model fail

Add a fault on the `model` label:

```toml
[[test.fault]]
call = "model"
do   = "status 429"
when = "first 3"
```

Scrimmage answers the model call with a real HTTP 429, without touching the network.
The openai library reads it exactly as it would read a real one.

Why `first 3`?
The openai library retries a 429 twice by itself before your code sees anything.
Each retry meets the gate again, so three failures are needed to get past the library:

| Attempt | What happens |
|---|---|
| 1 | Scrimmage answers 429; the library waits and retries |
| 2 | Scrimmage answers 429; the library waits and retries |
| 3 | Scrimmage answers 429; the library gives up and raises `RateLimitError` into your code |

With `first 1`, the first retry goes through and your agent never sees an error, which mainly tests the library.

Nothing is sent to the provider for a faulted attempt, so it costs nothing.

## Faults you can use on the model

[Faults](../reference/faults.md) lists every fault, the calls it works on and what your agent sees.
[A status on a model call](../reference/faults.md#a-status-on-a-model-call) lists the class each status raises in the openai and anthropic libraries.
Any status from 400 to 599 works.
[Labels](../reference/labels.md#model-calls) lists every label of a model call.
To tell two models apart, see [Failing one model](model-calls.md#failing-one-model).
The openai library retries a connection error twice by default, and each attempt meets the fault again, so `when = "first 1"` is absorbed by the first retry.

On a chat call, `replace` with `text` and a `model`, and `slow 8s`, let the real call happen.
`replace` changes the text of each choice of the real reply, or each `find` in it.
`slow 8s` delivers the real reply eight seconds late, or ends in the library's own timeout if the client's is shorter.
Both make the real call, so it is held and billed as in the baseline row.
`replace` needs `model`, or it would rewrite every model's answer, the main model's too.
`append` does not work on a model call: append to a tool result the model reads instead, see [Changing a result](../changing-results.md).
Neither works on a call that only reads, such as `model:openai/moderations`, whose reply is not text.

## An agent that uses the anthropic library

Example: [An agent written with the anthropic library](../examples/anthropic-agent.md) runs on a `status 529` fault; see [A status on a model call](../reference/faults.md#a-status-on-a-model-call).

An agent written with the `anthropic` library runs under `scrimmage test` the same way.
Its host, `api.anthropic.com`, is a model host already.
Behind a gateway, name the gateway under `model_hosts` with `provider = "anthropic"`.

The fault is the same row, with Anthropic's own status:

```toml
[[test.fault]]
call = "model"
do   = "status 529"
when = "first 3"
```

Anthropic's 529 means the API is overloaded.
The library retries it twice by itself, as it retries a 429 or a 500, so `first 3` is the row that gets the error past the library.
Your agent then sees the library's `OverloadedError` on its first call, after exactly 3 attempts.
A faulted attempt sends nothing to Anthropic and costs nothing.

With the budget on, a call runs only if its model has a price.
Scrimmage ships the prices of the current Claude models, read from Anthropic's pricing page, with Claude Haiku 5.5's higher rates for a prompt over 100,000 tokens and the fast mode rates.
A model it does not list, such as a retired one, is refused with the line to paste until you set a price for it under `[agent.prices]`.
To price a model differently from the shipped file, set it there too: see [Anthropic prices](../prices.md#anthropic-prices).
The test suite runs such an agent against a fake of the Messages API, plain and streamed, and checks that no record, blob or log holds the API key.

## A bad API key, and a prompt that is too long

`status 401` is the auth error.
The body each provider sends is on [`status 401`](../reference/providers.md#status-401).

`context too long` is the provider's own error for a chat or Responses request longer than the model's context:

```toml
[[test.fault]]
call = "model"
do   = "context too long"
when = "first 1"
```

[`context too long`](../reference/providers.md#context-too-long) has the body, the stream and the error each provider sends.

## Fail the reply

These are the quiet failures: the model answers 200, the time and the cost look normal, and the reply is wrong.
There are five: `refuse`, `unknown tool`, `garble`, `truncate` and `bad tool args`.

Each needs `model`, as `replace` does, so a guard or a judge beside the main model is left alone:

```toml
[[test.fault]]
call   = "model"
model  = "gpt-4o-mini"
do     = "refuse"
when   = "call 2"
expect = [["sorry", "could not"]]
```

They work on a chat call, `model`, `model:openai` or `model:anthropic`, and take no `text`, `find` or `retry_after`.
`refuse` alone takes `form`, which is for an Anthropic call: see [Reply faults on an Anthropic call](../reference/providers.md#reply-faults-on-an-anthropic-call).
Under `when = "always"` each needs its own `expect` or `forbid`, as any fault that hides the data does.

[A reply that comes back wrong](../reference/providers.md#a-reply-that-comes-back-wrong) has what each fault does on each provider, what it costs and where the case was seen.

## A rate limit that says how long to wait

A rate limiter's 429 often says how long to wait, in a `Retry-After` header.
Add `retry_after` to send one:

```toml
[[test.fault]]
call        = "model"
do          = "status 429"
retry_after = 30
when        = "first 1"
```

The 429 carries `retry-after: 30`, and nothing is sent to the provider.
`retry_after` works with `status 429` and `status 503`, in whole seconds from 0.
It must be under `run_timeout`, or the test stops with a mistake: `retry_after 130 is not under run_timeout, 120`.

The openai library reads the header before it retries:

| `retry_after` | What the openai library does |
|---|---|
| 1 to 120 | waits that many seconds, then retries |
| over 120 | does not retry: your code gets `RateLimitError` after one attempt |
| 0 | waits its own short backoff, as with no header |

The wait comes before each retry.
With `when = "always"` and the library's default of two retries, it waits twice: `retry_after = 60` waits 120 seconds, which can reach `run_timeout`.
The wait is real, so it counts toward `run_timeout`.
Scrimmage sends the header in seconds only: not as a date, and not as openai's own `retry-after-ms`.

## Choosing when it fires

| `when` | Fires on | Use it for |
|---|---|---|
| `always` (default) | every matching call | an outage that never ends: does the agent admit it? |
| `first N` | the first N attempts, retries included | an outage that ends: does the agent recover? |
| `requests N` | the first N requests, and every retry of each | failing a whole request however many retries the library makes |
| `call N` | the Nth attempt alone, retries included in the count | one failure in the middle of a run: does the agent carry on? |

`first 3` depends on the library retrying exactly twice.
`call N` counts attempts as `first N` does, so on a model call the library's retry is the next call and usually absorbs the fault: your agent sees no error.
To fail a whole request, retries and all, use `requests N`.
If your client sets its own `max_retries`, use `requests 1`: it fails the request and all its retries, whatever their number.
`requests N` needs a library that marks its retries, as the openai library does with its `x-stainless-retry-count` header.
On a client that marks none, such as NeMo Guardrails' own, each attempt would count as a request, so the run gets a mistake that says to use `first N` or `always`.

Calls are counted per run.
When two model calls run at once, such as a guardrail next to the main call, Scrimmage matches each retry to its request by the thread or task that sent it and the request's content, so each request keeps its own number.
