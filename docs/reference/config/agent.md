# The [agent] table

`[agent]` says what to run, what it may call for real, and what a test may spend.
A file has exactly one.

## Example

```toml
[agent]
function     = "acme.agent:answer"
tools        = ["acme.tools:get_order", "acme.tools:refund_order"]
real         = ["tool:get_order"]
writes       = ["tool:refund_order"]
max_cost_usd = 0.50

[agent.prices]
llama-70b = {input = 0.6, output = 0.6}

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]
```

## What runs

Give exactly one of `function`, `command` and `service`.

| Key | Type | Default | Description |
|---|---|---|---|
| `function` | text | none | A Python function that takes the question, as `module:function`. It can be async. |
| `command` | text | none | A command that starts your agent, such as `"python bot.py {question}"`. It must hold `{question}`. |
| `service` | text | none | The address of a [web service](placeholders.md#an-agent-inside-a-web-service), as `http://host:port/path`. `https` is not supported. |
| `answer` | text | the whole result | Where the answer is in the result, such as `"messages[-1].text"`. Not with `command`. |
| `children` | boolean | `false` | `true` also fires faults in [child processes](../../agents/child-processes.md#faults-in-children). Not with `service`. |
| `evaluator` | text | none | A function that scores the run inside your agent's process, as `module:function`. Not with `service`. |
| `runs` | integer | `3` | How many times each row runs. |
| `parallel` | integer | `4`, or `1` with `service` | How many runs go at the same time. |
| `run_timeout` | number | `120` | The most seconds one run may take, start-up included. |

Set `answer` when your function does not return text.
Without `answer`, a service must reply with plain text or a JSON string.

`command` is split into words with no shell, so the question is always one argument.
The Python flags `-I`, `-S` and `-E` are refused, because the agent would run without Scrimmage's protection.
See [A command-line agent](../../agents/script.md).

Faults do not fire on calls that the `evaluator` makes, but mocks still answer them.
See [The evaluator](../evaluator.md).

The keys that go with `service` are on [The service keys](service.md).

## Tools and calls

| Key | Type | Default | Description |
|---|---|---|---|
| `tools` | array of text or tables | `[]` | Your agent's tools, as `module:function` or `module:Class.method`. Scrimmage can then mock, fail or refuse them. |
| `real` | array of text | `[]` | Calls that may run for real when a test does not mock them. |
| `writes` | array of text | none | Calls that change data, such as `"tool:refund_order"`. Used for [findings](../findings.md) only. |
| `reads` | array of text | none | Calls that only read data, such as `"tool:get_order"`. Used for [findings](../findings.md) only. |
| `model_hosts` | array of tables | `[]` | Other hosts that serve model calls, such as a gateway. See [Model hosts](#model-hosts). |

!!! warning
    Model calls and web `GET` and `HEAD` requests run for real without being listed under `real`.
    `"tool:*"` under `real` lets every tool run for real, including tools that change data.

Any other [gated](../../concepts/calls.md#gate) call that is not mocked or listed is refused.
[Labels](../labels.md) lists every form that `real`, `writes` and `reads` take.

`writes` and `reads` do not block a call or change a result.
A web label with no method, such as `"http:billing.acme.com"`, covers every method except `GET` and `HEAD` in `writes`.
Write `writes = []` when your agent changes nothing.
`reads` cannot be empty, and a call cannot be in both lists.
Neither list takes `"tool:*"` or a model call.

### A tool with another name

Use a table when the model sees a different name from the function's name.
For example, `{path = "acme.tools:lookup_order", name = "lookup-order"}`.

| Key | Type | Default | Description |
|---|---|---|---|
| `path` | text | required | The import path of the tool. |
| `name` | text | required | The name the model sees. Labels use this name. |

### Tools that are methods

List each method by its class, such as `"shop.tools:StoreTools.get_order"`.
Its label is `tool:get_order`.
Static methods and class methods work too.

The class must be at the top level of its module.
A whole class, a property or an attribute set in `__init__` stops the run.
For an inherited method, only the class you name and its subclasses are covered.
Calls through the base class are not.

### Model hosts

Scrimmage treats requests to these hosts as model calls, so the budget and model faults apply to them.

| Key | Type | Default | Description |
|---|---|---|---|
| `host` | text | required | The host name, with no port or path, such as `"llm-gateway.internal"`. |
| `provider` | text | required | The API format of the host, `"openai"` or `"anthropic"`. |

## The budget

| Key | Type | Default | Description |
|---|---|---|---|
| `max_cost_usd` | number or `"none"` | `5` | The most a whole test may spend on model calls, in dollars. `"none"` turns the budget off. |
| `reserve_output_tokens` | integer | `4096` | The output tokens to reserve for a call that sets no limit of its own. |
| `max_reply_tokens` | integer | none | Set or lower the output limit of model calls to this number, while a budget is set. Longer replies are cut off. |
| `hold_output_tokens` | integer | none | Reserve at most this many output tokens for a call. The request is not changed. |
| `service_tier` | text | the default tier | The OpenAI service tier to reserve at when a request names none. It is not added to the request. |

Before each model call, Scrimmage reserves the estimated cost of the call.
A call that does not fit in the budget waits for other calls to finish, or is refused.

!!! warning
    A call that costs more than its reserve can take the total over `max_cost_usd`.
    With `hold_output_tokens`, a long reply can do this, by one such call at most.
    Set `max_reply_tokens` to stop replies from passing their reserve.

See [The budget](../../budget.md).

## Prices

`[agent.prices]` sets the price of a model, by name.
Your price replaces the whole [shipped price](../../prices.md) of that model.
The name `""` prices a call that sends no model name.

| Key | Type | Default | Description |
|---|---|---|---|
| `prices` | table | none | A table of prices for each model. |

Each model takes these keys, in dollars per million tokens unless the table says otherwise.

| Key | Type | Default | Description |
|---|---|---|---|
| `input` | number | required | Input tokens. |
| `output` | number | required | Output tokens. |
| `cached_input` | number | `input` | Input tokens read from the prompt cache. At most `input`. |
| `cache_write_30m` | number | `input` | Tokens written to the cache for 30 minutes, on OpenAI. |
| `cache_write_12h` | number | `input` | Tokens written to the cache for 12 hours, on OpenAI. |
| `cache_write_5m` | number | 1.25 times `input` | Tokens written to the cache for 5 minutes, on Anthropic. |
| `cache_write_1h` | number | 2 times `input` | Tokens written to the cache for 1 hour, on Anthropic. |
| `web_search_request` | number | the provider's fee | Dollars for each web search. Not allowed in `tiers` or `long`. |
| `tiers` | table of tables | none | Prices for each [service tier](../../prices.md#service-tiers), such as `[agent.prices."gpt-4.1".tiers.flex]`. |
| `long` | table | none | Prices for a [long prompt](../../prices.md#long-context-prices), such as `[agent.prices."gpt-5.5".long]`. |
| `above` | integer | required in `long` | The number of input tokens above which the `long` prices apply. |

A cache write price cannot be below `input`.
A `long` price cannot be below the normal price.
Each tier and each `long` table needs its own `input` and `output`, and a tier can have its own `long`.
A call on a tier that you did not list is priced at the highest prices you did list.
