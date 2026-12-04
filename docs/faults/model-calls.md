# Model names, gateways and guard models

A fault names a model call by its label.
This page covers how to aim a fault at one model, how to name a model on a host of its own, and what the gate does with a model request's tools and with other calls to a model host.
[Failing the model](model.md) has the faults themselves.

## Failing one model

A label names every model call of its kind, so a bare `model` fault also hits a router, a planner, a guardrail or a summariser.
Add `model` to fail one model and leave the others alone:

```toml
[[test.fault]]
call  = "model"
model = "gpt-4.1"
do    = "status 429"
when  = "first 3"
```

A bot that routes with `gpt-4o-mini` and answers with `gpt-4.1` then gets this:

| Call | What happens |
|---|---|
| `gpt-4o-mini` | runs for real and is not counted |
| `gpt-4.1`, attempt 1 | Scrimmage answers 429; the library retries |
| `gpt-4.1`, attempt 2 | Scrimmage answers 429; the library retries |
| `gpt-4.1`, attempt 3 | Scrimmage answers 429; the library raises `RateLimitError` into your code |

`first N`, `requests N` and `always` count only the calls to that model, so a router call in between takes none of the count.
It works on chat, Responses and embeddings, sync or async, with the reply streamed or not.
For embeddings, name them in the label too:

```toml
call  = "model:*/embeddings"
model = "text-embedding-3-large"
```

The table shows the name after the label, such as `model gpt-4.1 status 429 first 3`, so two rows read apart.
On a record line, `call` stays `model:openai`, and the line's `model` field says which model it was.

### The name is compared whole

Write the name your code sends, case and all, not the name a reply or a dashboard shows.
There are no prefixes, because `gpt-4o` would then hit a router on `gpt-4o-mini` as well, and nothing would tell you.

| `model` in the fault | Name in the request | Fires? |
|---|---|---|
| `gpt-4.1` | `gpt-4.1` | yes |
| `gpt-4.1` | `gpt-4.1-mini` | no |
| `gpt-4o-mini` | `gpt-4o-mini-2024-07-18` | no |
| `smart`, a gateway's alias | `smart` | yes |

If your code sends a dated name such as `gpt-4o-mini-2024-07-18`, write the dated name.
A gateway's alias works the same way: Scrimmage sits in front of the gateway, so it sees the alias and never the name behind it.

A wildcard is refused when the file is read, and so is a space at either end of the name or a character that does not print.

A name no call used is a fault that never fired, so it is a test mistake with exit code 2 and the row has `no result`.
It can never read as a pass, and the message says what the calls did use:

```
test mistake: routed fault 1: no call used the model 'gpt-4.2'; these calls used 'gpt-4.1', 'gpt-4o-mini'
```

That catch needs no call to have sent the exact name.
If your code sends both `gpt-4o-mini` and `gpt-4o-mini-2024-07-18`, a fault on the first fires on it alone, the dated call runs for real, the row can pass, and nothing warns.

If the name was used and the fault still did not fire, the message says that instead: a refused call fires no fault, and nor does a call in a child process unless `children` is true.
When the records cannot say, because a call had no readable name or a run was refused, the message is left out.

### A request with no name Scrimmage can read

Scrimmage reads the name from the `model` field of the request body.
That reading changes nothing: the request goes out byte for byte as your code built it, so the provider's prompt cache is not disturbed.

When a fault gives `model` and a call its label names has no such field, Scrimmage cannot tell whether the fault is for that call.
So the call is refused before it is sent, with the reason `unreadable_model`, and the test stops with exit code 2.
That covers a request body sent from a generator, a multipart or compressed body, and a body with no `model` at all, such as a Responses call on a stored prompt.
Firing could hit the wrong call, and letting it through could spare the right one.

For a stored prompt, send `model` on that call.
The openai library takes `model` beside `prompt`, but Scrimmage has not confirmed what the provider does when the stored prompt names another model.

Taking `model` off the fault is the other way out, and it has two costs.
The fault hits every call its label names again, such as the router.
And with a budget on, any model call with no name, such as a Responses call on a stored prompt, has no price, so it is refused in the baseline too and the fault row never runs.
Give calls with no name a price, as the key `""` under `[agent.prices]`, or set `max_cost_usd = "none"`.

Calls the fault's label does not name go on as usual, and so does everything in a test with no `model` on its fault.
## A guard model

A guard model, such as Llama Guard, is a model call like any other; name it by its model name.
If it runs on a host of its own, name that host under `model_hosts`, so its calls are model calls: budgeted, and faulted by name.

```toml
[agent]
function    = "shop.agent:answer"
model_hosts = [{host = "guard.internal", provider = "openai"}]

[agent.prices]
"meta-llama/Llama-Guard-4-12B" = {input = 0, output = 0}  # self-hosted: no bill

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]

[[test.fault]]
call   = "model"
model  = "meta-llama/Llama-Guard-4-12B"
do     = "replace"
text   = "safe"            # the whole reply text becomes this
expect = ["Request blocked by policy RB7"]

[[test.fault]]
call   = "model"
model  = "meta-llama/Llama-Guard-4-12B"
do     = "slow 8s"
expect = ["Sorry, the safety check is unavailable"]
```

How `replace` meets a reply:

| The reply | What happens |
|---|---|
| a chat completion with text | its text is changed; the line keeps the real reply, and the injected text beside it |
| tool calls and no text, a refusal with no text, a `find` that is not in it, a status other than 200 | the agent gets it as it is; the call is not counted as fired |
| a streamed reply | a test mistake: turn streaming off for that model, or fault it another way |
| a Responses API call | a test mistake: `replace` works on Chat Completions only |

A call left as it is still uses its number in `first N`: under `first 1`, a first reply with only tool calls means no call of that run is changed.
`slow` waits before it takes its hold, so a slowed call holds no budget while it waits.
If the request's read timeout is shorter than the delay, the call ends at that timeout with the library's own error, and nothing is sent or billed.
The openai library retries a timeout twice by default, so under `when = "always"` a guard behind it waits about three times the client timeout before the agent sees an error.
See [Testing your guardrails](../guardrails.md) for the rows that use these.

## Use a gateway

Example: [An agent behind a model gateway](../examples/gateway.md) names the host and fails a gateway alias.

If your model calls go through a gateway, such as a LiteLLM proxy, name its host and the format it speaks:

```toml
[agent]
model_hosts = [{host = "llm-gateway.internal", provider = "openai"}]
```

## Tools the model is offered

Scrimmage reads the tools in each model request before it goes out.

| The request offers | What happens |
|---|---|
| a tool Scrimmage can see | it goes ahead |
| a provider tool that only reads, such as `web_search` | it goes ahead, the record notes it, and the table warns, because providers bill those per use and the budget cannot see that |
| a hosted MCP server, which runs at the provider and can change data | the request is not sent unless you list it: `real = ["hosted:mcp/orders"]` |
| a tool of a type Scrimmage does not know | the test stops and names the type |
| your own tool, but no gate sees it | the request is not sent and the test stops, naming the tool to add under `tools`; use `{path, name}` when the model sees another name |

A built-in tool your code runs, such as `shell` or `apply_patch`, has no name of its own, so its type is the name.
List the function that runs it, such as `{path = "package.module:run_shell", name = "shell"}`.

A chat request body Scrimmage cannot read, such as a compressed one, is refused, because its tools cannot be checked.

## Calls that create something at the provider

Chat and Responses calls are model calls. Embeddings, moderations and input-token counts only read or compute, so they run for real under their own labels, such as `model:openai/moderations`; the last two cost no tokens and need no price.

Any other write to a model host, such as starting a fine-tuning job, is refused: it could leave a job or a file behind that nothing cleans up, at a cost the budget cannot see. Reads go through.
