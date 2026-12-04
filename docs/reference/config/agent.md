# The [agent] table

`[agent]` says what to run, what it may call for real, and what a test may spend.
A file has exactly one.
Give exactly one of `function`, `command` and `service`.

## What runs

| Key | Type | Default | Description |
|---|---|---|---|
| `function` | text | none | The agent, as `module:function`. Scrimmage calls it with the question and waits for it if it is async. |
| `command` | text | none | The agent as a script, such as `"python bot.py {question}"`. It is split into arguments like a shell's words, and the question fills `{question}` as part of one argument, with no shell. |
| `service` | text | none | An agent inside a web service, as `http://host:port/path`. Each run is one `POST` there. |
| `answer` | text | the returned text, or a service's whole reply | Where the answer is in what the function returns, such as `"messages[-1].text"`, or in a service's JSON reply, such as `"reply"`. With `function` or `service`. |
| `children` | boolean | `false` | `true` fires faults in child processes too, and lets a child on another Python join if it has Scrimmage installed. Not with `service`. |
| `evaluator` | text | unset | A function in the agent's own process that scores the run, as `module:function`, such as a benchmark's evaluator that replays the agent's reads and writes after it answers. |
| `runs` | integer | 3 | How many times each row runs. It is one number for every row, the baseline and each fault; a row cannot have its own. |
| `parallel` | integer | 4; 1 with `service` | How many runs go at the same time. |
| `run_timeout` | number | 120 | Seconds one run may take before it is stopped and marked "timed out". It counts from when Scrimmage starts the program, so start-up time counts too. |

For `function`: Give exactly one of `function`, `command` and `service`.
For `command`: Must hold `{question}`.
For `command`: See [An agent run as a script](../../scripts.md).
For `service`: `https` is not read in this version.
For `service`: See [An agent inside a web service](placeholders.md#an-agent-inside-a-web-service).
For `answer`: A `command` agent refuses it: `answer` works only with `function` or `service`.
For `answer`: Required when the function returns anything but text, as the whole value would hold tool results too.
For `answer`: See [Agents on a framework](../../frameworks.md).
For `children`: See [Faults in children](../../scripts.md#faults-in-children).
For `evaluator`: Scrimmage wraps it when its module is imported, and marks every call made while it runs with `"evaluator": true` in the record.
For `evaluator`: A fault never fires on a marked call, a mock still answers it, and its line says `"fault_skipped": true` when a fault names it.
For `evaluator`: The finding for [a write after a failed read](../../judging.md#a-scorer-in-the-agents-process), the count of tool calls and whether the fault fired read only the agent's own calls.
For `evaluator`: A note says so when no run recorded a call inside it.
For `evaluator`: Its package is added to the imports the agent may make.
For `evaluator`: Not with `service`.
For `runs`: Two identical `[[test.fault]]` rows are refused, so raise `runs` to run every row more often.

Scrimmage calls `function` with the test's `question` as one text.
If your agent takes something else, such as a LangGraph graph that takes a dict, write a small wrapper that turns the question into the agent's own input, and name the wrapper in `function`.

## Tools and calls

| Key | Type | Default | Description |
|---|---|---|---|
| `tools` | array of text or tables | `[]` | The agent's own tools, as `module:function` import paths, or `module:Class.method` for a tool that is a method. Scrimmage swaps each one for a gate when your code imports its module. |
| `real` | array of text | `[]` | Calls that are safe to run for real when a test does not mock them, such as `"tool:check_inventory"`. |
| `writes` | array of text | unset | The calls that change something, in the form `real` uses: `"tool:refund_order"`, `"mcp:tickets/create_ticket"`, `"http:api.acme.com POST /refunds"`, or `"http:billing.acme.com"` for every method but `GET` and `HEAD`. |
| `reads` | array of text | unset | The calls that only read, in the same form as `writes`: `"tool:get_order"`, `"mcp:tickets/get_ticket"`, `"http:api.acme.com GET"`. |
| `model_hosts` | array of tables | `[]` | Extra hosts whose requests are model calls, such as a gateway, each with the format it speaks: `[{host = "llm-gateway.internal", provider = "openai"}]`, or `provider = "anthropic"` for a host that speaks the Messages API. |

For `tools`: Scrimmage finds the module the way an import does, asking the finders on `sys.meta_path` and importing nothing itself, so a package installed with `pip install -e` or `uv pip install -e` works.
For `tools`: A finder of your own that imports a module outside the standard library while it looks stops the run, with the finder named.
For `tools`: When the model sees a different name, write `{path = "package.tools:lookup_order", name = "lookup-order"}`; labels use the name the model sees, which for a method is its own name.
For `tools`: See [Tools that are methods](#tools-that-are-methods).
For `real`: Other forms are `"tool:*"` for every tool, `"mcp:docs/search"` for a tool on an MCP server, `"hosted:mcp/orders"` for a hosted MCP server, `"process:python"` for a Python child that does not join, or a web write such as `"http:orders.acme.internal POST /refunds"`.
For `real`: Model calls are not listed: they are real unless a fault names them.
For `writes`: Scrimmage does not guess what a call does, so you say.
For `writes`: With it, a fault row gets a finding when the agent makes one of these after the faulted call failed, before a successful retry of it: a heuristic, never a failure and never a change to the exit code; see [A write after a failed read](../../judging.md#a-write-after-a-failed-read).
For `writes`: `"tool:*"` and model calls are refused.
For `writes`: `[]` says the agent has none; unset says nothing, so no row is checked for it and `scrimmage check` notes it.
For `reads`: With `writes` set too, a run that makes a listed write with no successful listed read before it, in the same process, gets a finding: a heuristic, never a failure and never a change to the exit code, labelled so wherever it shows; see [Findings](../../judging.md#findings).
For `reads`: Scrimmage does not compare arguments, so the read need not be of the same thing.
For `reads`: `[]`, `"tool:*"` and model calls are refused, and a call cannot be in both lists.
For `reads`: Unset, or with `writes` unset, the finding is off, and `scrimmage check` notes a file that sets only one of the two.
For `model_hosts`: A host name only, with no port.

The forms `real` takes are `"tool:<name>"`, `"tool:*"` for every tool, `"mcp:<server>/<tool>"`, `"hosted:mcp/<label>"`, `"process:<program>"`, `"process:python"` for a Python child that does not join, and `"handoff:<name>"`.
A web call is `"http:<host>"`, `"http:<host> POST"` or `"http:<host> POST /refunds"`.
See [Labels](../labels.md) for each form.
Scrimmage imports only modules under your agent's own top-level packages, the ones `function` and `tools` name.
For a script, that is the ones `tools` names.


### A tool with another name

When the model sees a different name, write a table instead of a path:

| Key | Type | Default | Description |
|---|---|---|---|
| `path` | text | none | The import path of the tool. Required. |
| `name` | text | none | The name the model sees, such as `"lookup-order"`. Required. |

```toml
tools = [{path = "package.tools:lookup_order", name = "lookup-order"}]
```

Labels use the name the model sees, which for a method is the method's own name.

### Tools that are methods

List a method by its class, such as `"shop.tools:StoreTools.get_order"`.
The model sees `get_order`, so the label is `tool:get_order`.
Scrimmage gates the method on the class when the module loads, so every instance goes through the gate, whether it was made before or after.
Mocks and faults work as on a function, and a mock is built from the method's return annotation.
The record never holds `self` or `cls`, only the arguments after them.

| What the path names | What happens |
|---|---|
| a method, a `staticmethod` or a `classmethod`, sync or async | gated, of the same kind |
| a method a base class defines, named through a subclass, `StoreTools.get_order` | gated on `StoreTools` and its subclasses; the base class and its other subclasses are left alone |
| an alias in the class body, `fetch = get_order` | gated with the method, under the same label |
| a method of a class whose metaclass refuses new attributes | the run stops, with the reason |
| the class itself, `shop.tools:StoreTools` | the run stops: list each method instead |
| a property or a plain attribute | the run stops: it is not a method |
| an attribute your code sets in `__init__` | the run stops: define it as a method |
| a method on a nested class, `Outer.Inner.method` | refused when the file is read: move the class to the top of its module |

### Model hosts

Each item of `model_hosts` is a table:

| Key | Type | Default | Description |
|---|---|---|---|
| `host` | text | none | A host name only, with no port or path, such as `"llm-gateway.internal"`. Required. |
| `provider` | text | none | The format the host speaks: `"openai"`, or `"anthropic"` for a host that speaks the Messages API. Required. |

## The budget

| Key | Type | Default | Description |
|---|---|---|---|
| `max_cost_usd` | number or `"none"` | 5 | The most the whole test may spend on model calls, in dollars. `"none"` turns the budget off, on purpose. |
| `reserve_output_tokens` | integer | 4096 | The output tokens a budget hold assumes when a request does not set `max_tokens`. |
| `max_reply_tokens` | integer | off | Set or lower every model call's output limit to this many tokens, so the provider stops a reply there and the hold is the most the call can cost. Off by default. |
| `hold_output_tokens` | integer | off | Hold every model call for at most this many output tokens, and send the request as the agent wrote it. |
| `service_tier` | text | the default tier | The service tier OpenAI bills a model request that names none, such as `"priority"`. It is used only to hold the budget before the call, at that tier's rates. |

For `reserve_output_tokens`: A call that does not fit while others hold the budget waits for them; see [When calls in flight hold the budget](../../budget.md#when-calls-in-flight-hold-the-budget).
For `max_reply_tokens`: See [Two calls the hold gets wrong](../../budget.md#two-calls-the-hold-gets-wrong).
For `hold_output_tokens`: The cap becomes soft: a reply longer than the hold can pass `max_cost_usd`, by one call at most, as such calls run one at a time, across all runs, and wait on the run's own time; set `max_reply_tokens` or `parallel = 1` when replies are long.
For `hold_output_tokens`: The report names it.
For `hold_output_tokens`: `scrimmage init --probe` writes 16384 when it sees a request for more.
For `hold_output_tokens`: Use `max_reply_tokens` instead to keep the cap hard.
For `hold_output_tokens`: See [Holding less without changing the request](../../budget.md#holding-less-without-changing-the-request).
For `service_tier`: Scrimmage never adds it to the request.
For `service_tier`: See [Service tiers](../../prices.md#service-tiers).

A call that does not fit while others hold the budget waits for them.
See [When calls in flight hold the budget](../../budget.md#when-calls-in-flight-hold-the-budget).
With `hold_output_tokens`, a reply longer than the hold can pass `max_cost_usd` by one call at most, as such calls run one at a time, across all runs.
Use `max_reply_tokens` to keep the cap hard, or `parallel = 1` when replies are long.
`scrimmage init --probe` writes 16384 when it sees a request for more.
See [Two calls the hold gets wrong](../../budget.md#two-calls-the-hold-gets-wrong) and [Holding less without changing the request](../../budget.md#holding-less-without-changing-the-request).
Scrimmage never adds `service_tier` to the request.
See [Service tiers](../../prices.md#service-tiers).

## Prices

| Key | Type | Default | Description |
|---|---|---|---|
| `prices` | table | empty | Prices for other models, as the table below. The key `""` prices a call that sends no model name. |

`[agent.prices]` prices models the shipped price file does not know, or that you price differently, in dollars per million tokens.
See [Where prices come from](../../prices.md#where-prices-come-from).

```toml
[agent.prices]
llama-70b = {input = 0.6, output = 0.6}
acme-gpt = {input = 2.0, cached_input = 0.5, output = 8.0}
```

Each model's table takes these keys:

| Key | Type | Default | Description |
|---|---|---|---|
| `input` | number | none | The price of an input token. Required. |
| `output` | number | none | The price of an output token. Required. |
| `cached_input` | number | `input` | The price of an input token the provider served from its prompt cache. Optional, and at most `input`. |
| `cache_write_30m` | number | `input` | The price of an input token the provider wrote to its prompt cache for 30 minutes. Optional, and at least `input`. |
| `cache_write_12h` | number | `input` | The same for a token written for 12 hours, a choice on the Responses API. Optional, and at least `input`. |
| `cache_write_5m` | number | 1.25 times `input` | The same for a token written for 5 minutes. Optional, and at least `input`. |
| `cache_write_1h` | number | 2 times `input` | The same for a token written for 1 hour. Optional, and at least `input`. |
| `web_search_request` | number | the price file's fee | Dollars for each web search a reply counts, not for a million tokens. Optional. |
| `tiers` | table of tables | empty | The rates of each service tier, as a table of tables, such as `[agent.prices."gpt-4.1".tiers.flex]`. Each tier takes the same keys, and needs `input` and `output`. |
| `long` | table | none | The rates of a long prompt, as a table such as `[agent.prices."gpt-5.5".long]`. It takes the same rate keys, needs `input` and `output`, and needs `above`, a whole number of input tokens. |
| `above` | integer | none | In `long`: the number of input tokens above which the long rates apply, 1 or more. Required there. |

For `cached_input`: Without it, cached tokens cost the full `input` price, which can only overstate the cost.
For `cache_write_30m`: Without it, written tokens cost the full `input` price, as on a model that charges nothing extra to write its cache.
For `cache_write_5m`: Read and checked like the other write rates, in a model, a tier and a `long` table.
For `cache_write_5m`: Anthropic's calls use it; OpenAI's do not.
For `cache_write_5m`: A row that leaves it out is settled at 1.25 times `input`, Anthropic's own multiple.
For `cache_write_1h`: Anthropic's calls use it; OpenAI's do not.
For `cache_write_1h`: A row that leaves it out is settled at 2 times `input`.
For `web_search_request`: Anthropic charges $0.01, and a row's own beats the price file's `[anthropic.fees]`, which beats that.
For `web_search_request`: Only a model's row takes it, not a tier or a `long` table.
For `tiers`: Optional.
For `tiers`: A tier not listed costs the model's own rates.
For `tiers`: See [Service tiers](../../prices.md#service-tiers).
For `long`: Optional.
For `long`: A tier may have its own `long`.
For `long`: See [Long-context prices](../../prices.md#long-context-prices).

Without `cached_input`, cached tokens cost the full `input` price, which can only overstate the cost.
A tier not listed costs the model's own rates.
A long call may not cost less per token than a short one, in any kind of token.
See [Service tiers](../../prices.md#service-tiers) and [Long-context prices](../../prices.md#long-context-prices).

## A service

The keys that go with `service` are on [The service keys](service.md).
