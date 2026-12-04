# Limits of this version

## Will Scrimmage work for your agent?

Six limits decide this.
Check them first.
Every other limit is on one of the pages listed below, by area.

- **OpenAI and Anthropic only.** Model calls are understood for OpenAI's API, for Anthropic's Messages API, and for gateways that speak either format; a call to another provider stops the test until you list it.
  Either name a gateway that speaks OpenAI's or Anthropic's format under `model_hosts`, or list the provider's host under `real`, where its calls run with no budget and no faults; see [Use a gateway](faults/model-calls.md#use-a-gateway).
  Anthropic's Messages API is recognized and its calls are counted, and the shipped price file prices the current Claude models, so a call with a budget on runs; a model it does not list is refused until you add a price under `[agent.prices]`.
  `replace`, `garble`, `truncate`, `refuse` and `unknown tool` work on an Anthropic reply, and `bad tool args` never will be:
  see [Reply faults on an Anthropic call](reference/providers.md#reply-faults-on-an-anthropic-call) and [`bad tool args` on an Anthropic call](reference/providers.md#bad-tool-args-on-an-anthropic-call).
- **LangChain and the Agents SDK only.** LangChain tools, which LangGraph runs, and the OpenAI Agents SDK's function tools are found by themselves; a tool on another framework is not gated.
  List each tool's function under `tools`; see [the `tools` setting](reference/config/agent.md#tools-and-calls).
- **A listed tool called past its gate with no model reply asking for it.** A tool under `tools` is gated through its module attribute.
  A module-level dict, list, tuple or set that holds the function, or one level inside one, is found as the module loads and stops the test before the agent runs.
  A function held anywhere else, such as on an object, in a `functools.partial` or in a tool object like `AGENT = Agent(tools=[refund_order])`, is found only in the run:
  when a model reply asked for the tool and the agent sent the model an answer to that call with no call at the gate, by which time it has run for real in each run that reached it before the stop: once with `parallel = 1`,
  in at most N runs already going with `parallel = N` (the default is 4 for a function or script agent and 1 for a service, so with the default up to 4 runs can each reach it), and once for each call when a reply calls it several times.
  That finding stops the whole test, so no other run, row or test starts.
  A call from such a place that no model reply asked for, or that follows a streamed reply, whose answer never goes back to the model, or that runs in another process, runs the real function with no gate, no mock and no refusal, and nothing reports it.
  Call the tool through its module when the agent calls it; see [A tool the gate cannot reach](safety.md#a-tool-the-gate-cannot-reach).
- **Not every HTTP client.** Web requests through httpx, httpx2, requests, urllib3, urllib.request, `http.client` and `aiohttp` are gated; raw sockets are not gated: nothing mocks, faults or refuses their requests,
  a request through a botocore pool or built by hand with `putrequest` leaves only an `ungated` notice line in the record, and a raw socket leaves nothing.
  A write through a botocore pool or a raw socket reaches the real system.
  A run that sends a request through one of those says so in the report, with the library, the host and the method.
  The openai SDK uses httpx2, so model calls are covered, and a model call through requests, urllib3, urllib.request, http.client or aiohttp is refused.
  Move the call to httpx or requests, or list the tool that makes it under `tools`; see [What is covered](web-requests.md#what-is-covered).
- **No streaming replies.** A service that streams its answer stops the test with exit 2, and a streamed model or web reply cannot take `replace` or `append`.
  Test a route that returns one reply; see [Each run](reference/service-protocol.md#each-run).
- **Rules match text, not meaning.** `expect` finds text, so "shipped" passes inside "has not shipped".
  Write a `forbid` for the wrong answer too; see [How text is compared](judging.md#how-text-is-compared).

If none of these applies, the area pages below are detail for your use case.

## Limits by area

- [How your agent runs](limits/agents.md): writing and checking a test, a function or a script, a web service, Docker Compose, Kubernetes, and programs and processes.
- [Tools, MCP and web requests](limits/calls.md): tools and frameworks, MCP tools, web requests and recorded mocks.
- [Faults and model calls](limits/model.md): the faults on a model call, and the providers and replies Scrimmage reads.
- [The budget and prices](limits/budget.md): how a call is held and settled, and the shipped prices.
- [Judging and records](limits/judging.md): judging an answer, and what a record keeps and removes.
