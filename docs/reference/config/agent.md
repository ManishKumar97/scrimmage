# The [agent] table

`[agent]` says what to run, what it may call for real, and what a test may spend.
A file has exactly one.
Give exactly one of `function`, `command` and `service`.

## What runs

| Key | Type | Default | Description |
|---|---|---|---|
| `function` | text | none | The agent, as `module:function`. Scrimmage calls it with the question and waits for it if it is async. |
| `command` | text | none | The agent as a script, such as `"python bot.py {question}"`. It must hold `{question}`. |
| `service` | text | none | An agent inside a web service, as `http://host:port/path`. Each run is one `POST` there. |
| `answer` | text | the returned text, or a service's whole reply | Where the answer is in what the function returns, such as `"messages[-1].text"`, or in a service's JSON reply, such as `"reply"`. Required when the function returns anything but text. |
| `children` | boolean | `false` | `true` fires faults in child processes too, and lets a child on another Python join if it has Scrimmage installed. Not with `service`. |
| `evaluator` | text | unset | A function in the agent's own process that scores the run, as `module:function`. Not with `service`. |
| `runs` | integer | 3 | How many times each row runs, 1 or more. One number for every row, the baseline and each fault. |
| `parallel` | integer | 4; 1 with `service` | How many runs go at the same time, 1 or more. |
| `run_timeout` | number | 120 | Seconds one run may take before it is stopped and marked "timed out". Above 0. |

The `command` line is split into arguments like a shell's words, and the question fills `{question}` as part of one argument, with no shell.
See [An agent run as a script](../../scripts.md).
`children` is explained in [Faults in children](../../scripts.md#faults-in-children).
`answer` is explained in [Agents on a framework](../../frameworks.md), and `service` in [An agent inside a web service](../../services.md).
If your agent takes something other than text, write a small wrapper that turns the question into the agent's own input, and name the wrapper in `function`.
`evaluator` suits a benchmark's own scorer that replays the agent's reads and writes after it answers.
Scrimmage marks every call made while the evaluator runs with `"evaluator": true` in the record, and a fault never fires on a marked call.
Scrimmage adds its package to the imports the agent may make.
The finding for a write after a failed read, the count of tool calls and whether the fault fired read only the agent's own calls, and a note says so when no run recorded a call inside the evaluator.
See [A scorer in the agent's process](../../judging.md#a-scorer-in-the-agents-process).
Two identical `[[test.fault]]` rows are refused, so raise `runs` to run every row more often.
`run_timeout` counts from when Scrimmage starts the program, so start-up time counts too.

## Tools and calls

| Key | Type | Default | Description |
|---|---|---|---|
| `tools` | array of text or tables | `[]` | The agent's own tools, as `module:function` import paths, or `module:Class.method` for a method. Scrimmage swaps each one for a gate when your code imports its module. |
| `real` | array of text | `[]` | Calls that are safe to run for real when a test does not mock them, such as `"tool:check_inventory"`. Model calls are not listed: they are real unless a fault names them. |
| `writes` | array of text | unset | The calls that change something, in the form `real` uses, such as `"tool:refund_order"`. Unset says nothing, and `[]` says the agent has none. |
| `reads` | array of text | unset | The calls that only read, in the same form as `writes`. Unset, or with `writes` unset, the finding is off. |
| `model_hosts` | array of tables | `[]` | Extra hosts whose requests are model calls, such as a gateway, each with the format it speaks. |

The forms `real` takes are `"tool:<name>"`, `"tool:*"` for every tool, `"mcp:<server>/<tool>"`, `"hosted:mcp/<label>"`, `"process:<program>"`, `"process:python"` for a Python child that does not join, and `"handoff:<name>"`.
A web call is `"http:<host>"`, `"http:<host> POST"` or `"http:<host> POST /refunds"`.
See [Labels](../labels.md) for each form.
Scrimmage finds the module of a tool the way an import does, asking the finders on `sys.meta_path` and importing nothing itself, so a package installed with `pip install -e` works.
A finder of your own that imports a module outside the standard library while it looks stops the run, with the finder named.
Scrimmage imports only modules under your agent's own top-level packages, the ones `function` and `tools` name.
For a script, that is the ones `tools` names.

`writes` and `reads` name the calls Scrimmage cannot classify by itself.
`"tool:*"` and model calls are refused in both, and a call cannot be in both lists.
`reads` refuses `[]`.
`writes` makes a fault row get a finding when the agent writes after the faulted call failed, before a successful retry of it.
That finding is a heuristic, never a failure and never a change to the exit code.
With `reads` set too, a run that makes a listed write with no successful listed read before it, in the same process, gets a finding as well.
Scrimmage does not compare arguments, so the read need not be of the same thing.
`scrimmage check` notes a file that sets no `writes`, or only one of the two.
See [A write after a failed read](../../judging.md#a-write-after-a-failed-read) and [Findings](../../judging.md#findings).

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
Mocks and faults work as on a function, and the record never holds `self` or `cls`.

| What the path names | What happens |
|---|---|
| a method, a `staticmethod` or a `classmethod`, sync or async | gated, of the same kind |
| a method a base class defines, named through a subclass, `StoreTools.get_order` | gated on `StoreTools` and its subclasses; the base class and its other subclasses are left alone |
| an alias in the class body, `fetch = get_order` | gated with the method, under the same label |
| a method of a class whose metaclass refuses new attributes | the run stops, with the reason |
| the class itself, `shop.tools:StoreTools` | the run stops: list each method instead |
| a property or a plain attribute | the run stops: it is not a method |
| an attribute your code sets in `__init__` | the run stops: define it as a method |
| a method on a nested class, `Outer.Inner.method` | refused when the file is read |

### Model hosts

Each item of `model_hosts` is a table:

| Key | Type | Default | Description |
|---|---|---|---|
| `host` | text | none | A host name only, with no port or path, such as `"llm-gateway.internal"`. Required. |
| `provider` | text | none | The format the host speaks: `"openai"`, or `"anthropic"` for a host that speaks the Messages API. Required. |

## The budget

| Key | Type | Default | Description |
|---|---|---|---|
| `max_cost_usd` | number or `"none"` | 5 | The most the whole test may spend on model calls, in dollars, above 0. `"none"` turns the budget off, on purpose. |
| `reserve_output_tokens` | integer | 4096 | The output tokens a hold assumes when a request does not set `max_tokens`, 1 or more. |
| `max_reply_tokens` | integer | off | Set or lower every model call's output limit to this many tokens, 1 or more. The hold is then the most a call can cost. |
| `hold_output_tokens` | integer | off | Hold every model call for at most this many output tokens, 1 or more, and send the request as the agent wrote it. The cap becomes soft. |
| `service_tier` | text | the default tier | The service tier OpenAI bills a model request that names none, such as `"priority"`. It is used only to hold the budget before the call. |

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
| `prices` | table | empty | Prices for other models, one table per model name, as below. The key `""` prices a call that sends no model name. |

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
| `cached_input` | number | `input` | The price of an input token the provider served from its prompt cache, at most `input`. |
| `cache_write_30m` | number | `input` | The price of a token written to the cache for 30 minutes, at least `input`. |
| `cache_write_12h` | number | `input` | The same for 12 hours, a choice on the Responses API, at least `input`. |
| `cache_write_5m` | number | 1.25 times `input` | The same for 5 minutes, at least `input`. Anthropic's calls use it, OpenAI's do not. |
| `cache_write_1h` | number | 2 times `input` | The same for 1 hour, at least `input`. Anthropic's calls use it, OpenAI's do not. |
| `web_search_request` | number | the price file's fee | Dollars for each web search a reply counts, not for a million tokens. Only a model's table takes it. |
| `tiers` | table of tables | empty | The rates of each service tier, such as `[agent.prices."gpt-4.1".tiers.flex]`. Each tier takes the rate keys above and `long`, and needs `input` and `output`. |
| `long` | table | none | The rates of a long prompt, such as `[agent.prices."gpt-5.5".long]`. It takes the rate keys and needs `input`, `output` and `above`. |
| `above` | integer | none | In `long`: the number of input tokens above which the long rates apply, 1 or more. Required there. |

Without `cached_input`, cached tokens cost the full `input` price, which can only overstate the cost.
A tier not listed costs the model's own rates.
A long call may not cost less per token than a short one, in any kind of token.
See [Service tiers](../../prices.md#service-tiers) and [Long-context prices](../../prices.md#long-context-prices).

## A service

These keys go with `service` only.
`start`, `control` and `control_tls` are explained on [Placeholders and service settings](placeholders.md).

| Key | Type | Default | Description |
|---|---|---|---|
| `start` | text | none | The command that starts a test copy of the service, such as `"uvicorn shop.service:app --port {port}"`. It must hold `{port}`. |
| `body` | table, array or text | none | The run's body, sent as JSON, which must hold `{question}` in a text value. Required with `service`. |
| `headers` | table of text | empty | The run's headers. A value may hold `${NAME}` and `{session}`, never `{question}`. |
| `record_grace_s` | number | 5 | How long a run's record stays open after its reply, for calls the service makes after it answers. 0 to 60. |
| `record_wait_s` | number | 10 | How much longer the runner waits for a run's last lines after the grace. Above 0, up to 120. |
| `ready_timeout` | number | 30 | How long Scrimmage probes the service before the first run, in seconds. Above 0, up to 600. |
| `background_real` | array of text | `[]` | Calls that work outside any request, such as a telemetry exporter, may make for real while a test runs. It is never read for a call inside a run, which `real` decides. |
| `control` | text | the loopback address of `SCRIMMAGE_CONTROL_URL` | The `ip:port` the runner listens on, for a service in a container to reach, such as `"172.17.0.1:8766"`. An address that is not loopback needs `control_tls`. |
| `control_tls` | table | none | The certificate chain and private key the control server speaks TLS with. Needs `control`. |

`https` is not read for `service`.
Raise `ready_timeout` for a service that is slow to load.
See [A service in a container](../../docker.md#a-service-in-a-container) for `control` and `control_tls`.

### The certificate and key

`control_tls` is a table, `{cert = "path", key = "path"}`, with paths from the folder of this file.
`scrimmage cert` makes the files.

| Key | Type | Default | Description |
|---|---|---|---|
| `cert` | text | none | The certificate chain, a PEM file. Required. |
| `key` | text | none | The private key, a PEM file you own, mode `600`. Required. |

A certificate that does not match the key, or is outside its dates, stops the test with exit 2.
`control_tls` is allowed on a loopback `control`, so a team can try its certificate on one machine.

### Calls outside any request

A thread a request without a run left running after its call returned is outside any request too.
Work the request waits for, and its background tasks, are not.
Outside any request, a process start is a write, listed as `process:<program>`, and so is a multiprocessing send, a process pool's task or a subinterpreter call, listed as `process:multiprocessing`.
A request sent to an app in the same process, through httpx's `ASGITransport` or `WSGITransport` or Starlette's `TestClient`, is no write, and the app runs as its caller.
A request to a `MockTransport`, or to a subclass of those transports, is a write.
