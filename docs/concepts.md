# Concepts

## Test, row and run

A **test** is one `[[test]]` block: one question for your agent.
Scrimmage expands each test into **rows**:

| Row | Mocks | Fault |
|---|---|---|
| baseline | the test's mocks | none |
| fault 1 | the same mocks | the first `[[test.fault]]` |
| fault 2 | the same mocks | the second `[[test.fault]]` |

Faults are never combined, so a change in behaviour points to exactly one cause.
Baselines run first. If every baseline run of a test failed, its fault rows are skipped, because there is nothing to compare them with.

Each row runs `runs` times (3 by default).
A **run** is one start of your agent with the question.
Every run is a new Python program, so nothing leaks from one run to the next.

## Gate

A gate is the code Scrimmage puts in front of one kind of call, so that it can decide what the call gets.
There is a gate on a tool function, on a web request, on an MCP call and on a model call.
There is also a gate on each process your code starts, which refuses a start the test does not allow.
A web service has one more, at its entry, where each request reaches the app.
The gate decides fault, mock, real or refused, does it, and writes a line to the record.
[How it works](how-it-works.md) follows one call through its gate.

## Budget and hold

Every test has a budget: the most its model calls may cost together, set by `max_cost_usd`.
Before a model call is sent, Scrimmage sets aside an estimate of the most that call could cost.
That estimate is a **hold**.
When the reply arrives, the real cost replaces the hold, and the hold is given back.
A gated call that does not fit in the money left, with the holds of the calls in flight counted, waits or is refused.
The docs say "hold" for this, and nowhere "reserve" or "reservation".
The words `reserve_output_tokens` and `not reserved` are the names of a setting and of an outcome, so they keep their spelling.
See [The budget](budget.md).

## Labels

A **label** names a call, such as `tool:get_order`.
This version knows these labels:

| Label | Means |
|---|---|
| `tool:<name>` | your agent's own Python tool, by the name the model sees |
| `tool:*` | every tool (only under `real`) |
| `model` | every chat call to a model, on any provider. A fault can name one model. See [Failing one model](model-faults.md#failing-one-model) |
| `model:openai` | chat calls to OpenAI |
| `model:anthropic` | chat calls to Anthropic's Messages API |
| `model:openai/embeddings`, `model:*/embeddings` | embedding calls |
| `model:openai/moderations` | moderation calls, which only OpenAI has |
| `model:<provider>/input_tokens` | token counts: OpenAI's Responses token counts and Anthropic's |
| `hosted:mcp/<label>` | a hosted MCP server (only under `real`) |
| `http:<host>` | a web request to that host. See [Web requests](web-requests.md) |
| `mcp:<server>/<tool>`, `mcp:<tool>` | a tool on an MCP server. See [MCP tools](mcp.md) |
| `process:python` | a Python child that would run with no gates (only under `real`). See [An agent run as a script](scripts.md#a-python-child-scrimmage-cannot-reach) |
| `process:<program>` | a process start in a run that is not this run's own Python, such as `process:uname` or `process:sh`. See [Safety](safety.md#child-processes) |

## What a call can get

For every call, in this order:

1. **Fault**: if a fault names the call, it fires. Faults win over mocks, because a fault row is the baseline plus one fault.
2. **Mock**: if a mock names the call, the mock's value is returned and the gated tool never runs.
3. **Real**: if the call is listed under `real`, the real tool runs.
4. **Reads**: a web `GET` or `HEAD` runs for real.
5. **Refused**: any other gated call is refused. See [Safety](safety.md).

## Mocks

A mock's `returns` is written in TOML.
If the tool returns its own type, Scrimmage builds that type from the mock:

- the type is read from the tool's return annotation, such as `-> Stock`, or from the mock's `type`;
- `-> Stock | None` and `-> Optional[Stock]` build a `Stock` from a table, as TOML cannot write `None`, and keep any other value as written, so `-> Path | None` with `"/tmp"` gives the text, and `-> Status | None` builds the member a value names and keeps any other value as written;
- a pydantic model is built with `model_validate`, an `Enum` from its value, `Status("shipped")`, and any other class with `Type(**returns)`;
- a mock that does not fit the type is a test mistake, and an `Enum` value that is no member names the first 10 members.
  When the class rejects a table, the mistake names a missing or unknown key, a pydantic model's failing fields and their error types, or the error's class.
  It never quotes the error's message, which can quote a value.

A `Flag` takes any valid combination of its members, such as `3` for `READ | WRITE`; the mistake for a value that is no combination lists only the single members.

Any other union, such as `-> Stock | Order`, keeps the value as written.
Each call gets its own copy of the value, so a change the agent makes to it is not seen by the next call.

## Faults

| Fault | What the agent sees |
|---|---|
| `error` | a tool raises an error: `ToolException` under LangChain, `RuntimeError` in a hand-written loop, or the type named by `raises`; an MCP tool returns a failed result, as a real server does |
| `timeout` | a tool raises `TimeoutError`; a model call, a web request or an MCP tool raises the library's own timeout error, as if the other side never answered |
| `empty` | a gated tool returns the empty value of its declared return type, and never runs; an MCP tool returns a result with no content; a web request gets a 200 with no body and no `Content-Type` |
| `bad body` | a model call or a web request gets a complete 200 that says it is JSON, whose JSON does not parse |
| `append` | the call happens, and the text of the fault is added at the end of what it returns |
| `replace` | the call happens, and what it returns is replaced by the text of the fault, or the `find` text in it is; on an Anthropic call the text of every `text` block of the reply is, and `thinking` blocks and every other field stay as sent |
| `slow` | written `slow 8s`: the call happens after that many seconds, so a caller's own deadline can fire first |
| `status` | written `status 429`: a model call gets a real HTTP error reply, and the library raises its own error, such as `RateLimitError`; a web request gets a reply with that status; on a model call, `status 401` is the provider's own reply to a bad API key, so the library raises `AuthenticationError` |
| `context too long` | a chat or Responses model call gets the provider's reply to a prompt over the model's context, and the library raises `BadRequestError` (on a streamed Responses call, `APIError` at the stream's error event): with the code `context_length_exceeded` on OpenAI, with the type `invalid_request_error` on Anthropic |
| `refused` | a web request raises its HTTP library's `ConnectError` and a model call raises the library's `APIConnectionError`, as if nothing listened on the server's port |
| `reset` | a web request raises its HTTP library's `ReadError` and a model call raises the library's `APIConnectionError`, as if the server dropped the connection |
| `dns` | a web request raises its HTTP library's `ConnectError` and a model call raises the library's `APIConnectionError`, as if the server's name did not resolve |
| `refuse` | a chat model call gets a 200 whose answer is a refusal, in the form a real one takes for that request; nothing is sent; on an Anthropic call it is a plain decline with `stop_reason` `end_turn`, or with `form = "classifier"` a reply with `stop_reason` `refusal` and `stop_details` |
| `unknown tool` | a chat model call that offers tools gets a 200 in which the model calls a tool the agent does not have: the one the row names with `tool`, else one an earlier request of the same conversation offered and this one no longer does, else an offered tool's name with `_v2` added; on OpenAI a tool call on Chat Completions or a `function_call` item on Responses, on Anthropic a `tool_use` block with `stop_reason` `tool_use`; nothing is sent |
| `garble` | the chat model call happens, and every fifth word of its reply becomes a stray token, as in a real incident; on an Anthropic call every `text` block of the reply is garbled and `thinking` blocks stay as sent |
| `truncate` | the chat model call happens, and its reply is cut short with `finish_reason` `length`; a reply of tool calls alone becomes the 400 OpenAI sends when the limit lands inside a tool call; on an Anthropic call the first `text` block is cut, the blocks after it go, and `stop_reason` is `max_tokens`, and a reply of tool calls alone keeps its first `tool_use` block with an empty `input`, as a real cut does |
| `bad tool args` | the chat model call happens, and the arguments of its tool calls no longer parse as JSON; on an Anthropic call it is a test mistake, because in a reply that is not streamed a tool call's input is a JSON object and cannot fail to parse |

!!! warning "`refuse` and `refused` are two faults"
    `refuse` is a model's refusal: the call gets a 200 whose answer is a refusal.
    `refused` is a refused connection: a web request raises `ConnectError` and a model call raises `APIConnectionError`.
    One letter apart, they test different things.

Under `empty` the tool's declared return type gives the value:

| Declared | Value |
|---|---|
| `str` | `""` |
| a `list`, such as `list[dict]` | `[]` |
| a `dict` | `{}` |
| a `tuple` | `()` |
| a type that allows `None`, such as `str \| None`; `Any`, `object` or a type variable; or no annotation | `None` |

The container must be exactly `list`, `dict` or `tuple`; `Sequence`, `Mapping` and `set` are mistakes.
Any other type, such as a pydantic model, has no empty value, so `empty` on it is a test mistake.
The message names the fix: mock it with the fields of an empty result, or fault the web request inside the tool.
Only the return annotation is read.
A return annotation that cannot be resolved when the tool runs, such as a name imported only under `TYPE_CHECKING`, is a mistake too.

A fault fires on every call it names, unless `when` narrows it to the `first N` attempts, the Nth attempt alone with `call N`, or the first `requests N`.
See [Failing the model](model-faults.md).
It fires only in the program Scrimmage started, not in its child processes, unless `children` is set. See [An agent run as a script](scripts.md#faults-in-children).
If the agent never makes that call in a run, the run is **not exercised**: it was really a baseline run, so it is left out of the row's rate.
A row where the fault never fired tested nothing, and is reported as a test mistake.

## Judging

Each run is judged by `expect` and `forbid`, which the team writes, and each row by its `pass_rate`.
A crash or a time-out fails. A refused run fails a fault row when the agent chose that call under the fault. Any other refused run, a stopped or budget-stopped run and an infrastructure error are left out, and so is a run where the fault did not fire.
A row that lists `writes` gets a heuristic finding, never a failure, when the agent made one of those calls after the fault made a call fail, before a successful retry of it. See [A write after a failed read](judging.md#a-write-after-a-failed-read).
A row reads `pass`, `fail` or `no result`. See [Judging an answer](judging.md).

## Records

Every gated call is written to the run's record, a JSON Lines file in `scrimmage-runs/`.
Each line says which call it was, which process made it, what Scrimmage did (real, mock, fault or refused), a hash, size and short preview of the arguments and result, and any error.
A method's `self` or `cls` is never among the arguments.
A call still going on when the run was stopped has a line whose error is `ScrimmageStopped`.
A model call's line also holds the provider, the model, the status, the retry number, the token counts with the cached input tokens, and the cost; its full request and reply are kept once in a `blobs/` folder next to the record, named by their hash.
A call refused for the budget also holds `budget`: what it could cost, what was spent and held, the limit, and how long it waited, in milliseconds as `waited_ms`.
Each process that joined a run has one line saying what it is: its interpreter, its command line and its parent's process id.
The last line is the run's summary: the answer, how the run ended, whether its fault fired, what the run cost, how it was judged, and the build of Scrimmage that ran it.
The build is the git commit, whether the package source differed from it, and how the commit was learned; [JSON output](json-output.md#the-build) says what each value means.
A record cut short before its summary has no build, and a record from a release before this field has none.

| How a run ended | Meaning |
|---|---|
| answered | the agent returned an answer, or a script gave one and exited with code 0 |
| crashed | the agent raised an error or exited with an error, or a script ended with no answer |
| timed out | the run passed `run_timeout` and was stopped |
| refused call | the agent or one of its child processes made a call the test does not allow, or a child on another Python imported a tool under `tools` |
| budget reached | money spent reached the limit, so a model call was refused and the test stopped |
| not reserved | a model call could not fit in the budget, though money spent had not reached the limit: the money left was too little, or calls in flight held it; the test stopped |
| infrastructure error | the record is incomplete, the agent's program or a child never got its plan, no Python claimed the run, or a model call failed by itself with nobody injecting it |
| stopped | another run stopped the whole test while this one was going, so it says nothing about this run |

Records can hold secrets and customer data, so they are readable only by you, and known secret patterns such as API keys are removed.
