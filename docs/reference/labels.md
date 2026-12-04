# Labels

A label names a call, such as `tool:get_order`.
A mock, a fault, `real`, `writes` and `reads` all name calls by label.
A record line holds the label of the call it describes.

## Every label

| Label | Names | Allowed in |
|---|---|---|
| `tool:<name>` | Your agent's own Python tool, by the name the model sees. | mock, fault, `real`, `background_real`, `writes`, `reads` |
| `tool:*` | Every tool. | `real`, `background_real` only |
| `model` | Every chat call to a model, on any provider. A fault can name one model. | fault |
| `model:openai` | Chat calls to OpenAI. | fault |
| `model:anthropic` | Chat calls to Anthropic's Messages API. | fault |
| `model:openai/embeddings` | Embedding calls to OpenAI. | fault |
| `model:*/embeddings` | Embedding calls on any provider. | fault |
| `model:openai/moderations` | Moderation calls, which only OpenAI has. | fault |
| `model:<provider>/input_tokens` | Token counts: OpenAI's Responses token counts and Anthropic's. | fault |
| `http:<host>` | A web request to that host. | mock, fault, `real`, `background_real`, `writes`, `reads` |
| `mcp:<server>/<tool>`, `mcp:<tool>` | A tool on an MCP server. | mock, fault, `real`, `background_real`, `writes`, `reads` |
| `hosted:mcp/<label>` | A hosted MCP server. | `real`, `background_real` only |
| `process:python` | A Python child that would run with no gates. | `real`, `background_real` only |
| `process:<program>` | A process start in a run that is not this run's own Python, such as `process:uname` or `process:sh`. | `real`, `background_real` only |
| `handoff:<name>` | An Agents SDK handoff that has an `on_handoff` callback. | `real`, `background_real` only |

## Tools

A tool name is letters, digits, `_` and `-`.
`tool:*` includes tools that write, so a call that misses a mock with `args` is not covered by it; see [Mocks that match arguments](config/mock.md#mocks-that-match-arguments).
For a tool that is a method, the label uses the method's own name.
See [Tools that are methods](config/agent.md#tools-that-are-methods).

## Model calls

A fault on `model` leaves embeddings alone, so you can fail the chat and keep your retrieval working, or the other way around.
The providers are `openai` and `anthropic`, and `*` stands for any provider before an operation.
The operations are `embeddings`, `moderations` and `input_tokens`.
To tell two models apart, add `model` to the fault; see [Failing one model](../faults/model-calls.md#failing-one-model).
Model calls never need listing under `real`, and they cannot be mocked: the test exists to see how the real model reacts.
A host that is not OpenAI's or Anthropic's names its format under `model_hosts`; see [The agent table](config/agent.md#model-hosts).

## Web requests

A request's label is `http:` and the host in the request's own URL, in lower case, such as `http:inventory.acme.internal`.
The port, any password in the URL and any proxy are not part of it, and a label with a port is rejected.
An IPv6 address is written `http:[::1]`.
Under `real`, a label can also name a method and a path, such as `http:orders.acme.internal POST /refunds`.
`http:*` is not allowed.
See [Web requests](../web-requests.md).

## MCP tools

The label of an MCP tool is `mcp:<server>/<tool>`, or `mcp:<tool>` when the server's name does not matter.
See [MCP tools](../mcp.md).

## Process starts and handoffs

`process:<program>` is the base name of the program a start runs.
See [Safety](../safety.md#child-processes) and [Child processes](../agents/child-processes.md#a-python-child-scrimmage-cannot-reach).
A handoff with no `on_handoff` callback runs no code of yours, so it is recorded as `handoff:<name>` and never refused, and a mock or a fault that names one is a mistake.
See [Handoffs](../agents/openai-agents.md#handoffs).
