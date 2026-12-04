# What a fault does on each provider

[Faults](faults.md) says what each fault is, the calls it works on and what your agent sees.
This page says what a fault puts on the wire of each provider's API: the bodies, the fields and the real replies they are copied from.
[Failing the model](../faults/model.md) says how to write the rows.

## Errors the provider sends

### `status 401`

`status 401` is the auth error.
On an OpenAI call its body is copied from a real OpenAI 401, the reply to a request with a key that was not real: the code `invalid_api_key`, and the message `Incorrect API key provided: sk-proj-****...xxxx. You can find your API key at ...`.
The key fragment in the message is made up.
As in the real reply, the content type is `text/plain` while the body is JSON; the openai library reads it either way.
OpenAI's Responses API sends the same 401 body, so a Responses call gets it too.
For the other statuses, a real Responses 404 and 400 have the same four fields and the same type as the body `status N` sends, with a message and a code that name the failed request, such as `model_not_found`; `status N` sends one generic message for each status.

### `context too long`

On an OpenAI call the openai library raises `BadRequestError` with `code` `context_length_exceeded` and does not retry it; on a streamed Responses call it raises `APIError`, as below.
On a Chat Completions call the `param` is `messages`; on a Responses call it is `input`.
An agent that shortens its prompt when it reads that code can be tested this way.
On a Chat Completions call the body is copied from a real reply, so its message names that request's numbers: `This model's maximum context length is 128000 tokens. However, your messages resulted in 140008 tokens.`
They are not your model's context or your prompt's length.
On a Responses call the body is copied from a real Responses reply, which has no numbers: `Your input exceeds the context window of this model. Please adjust your input and try again.`
A streamed Responses call gets what a real one gets, which is not a 400: a 200 event stream of `response.created`, `response.in_progress`, an `error` event and `response.failed`, all copied from a real reply.
The openai library yields the first two events and then raises `APIError`, not `BadRequestError`, with the same code and param, whether you iterate `responses.create(stream=True)`, use `responses.stream` or run async.
The failed response repeats the fields your request set, such as `max_output_tokens`, `text` and `reasoning`, with a new `resp_` id and the model name your request sent, not the snapshot OpenAI resolved; as in every built reply, its `tools` is empty.
That id counts as one a fault made: a later request that names it in `previous_response_id` is a test mistake, as after any faulted Responses reply.
It works on a chat or Responses call, `model` or `model:openai`, and not on a call that only reads, such as `model:*/embeddings`.
On an Anthropic call it works the same way and sends Anthropic's own 400: the error type `invalid_request_error` and the message `prompt is too long: ... tokens > ... maximum`, which the anthropic library raises as `BadRequestError` and does not retry.
Its numbers are copied from a real reply too.
A streamed Anthropic call gets the same 400, as the real API sends: it refuses a streamed request over the window before it streams, and the anthropic library raises `BadRequestError` whether you use `messages.create(stream=True)`, `messages.stream` or async.
It works on `model` or `model:anthropic`, and not on a call that only counts tokens, such as `model:anthropic/input_tokens`.

### `bad body`

On OpenAI, `bad body` sends the first 60 bytes of a real reply for the call: an embeddings reply on `model:openai/embeddings`, a Responses reply on `/responses`, and a chat reply on every other call, a moderation or a token count included.
On Anthropic, a chat call gets the start of a Messages reply and a token count gets the start of a token count reply.
The library does not retry a 200, so `bad body` meets one attempt.
On a streamed request it is a test mistake, and the call fails at once: a broken stream is a later fault.

## A reply that comes back wrong

Each fault copies a case seen in the real world:

| Fault | What your agent gets | Where it was seen |
|---|---|---|
| `refuse` | a refusal in place of the answer | OpenAI's Structured Outputs guide, and a forum report of `gpt-4o-mini` refusing in plain text |
| `unknown tool` | a call to a tool your agent does not have, on OpenAI and on Anthropic | a documented mechanism: tools that change during a session, as in the MCP specification's `notifications/tools/list_changed`; see [`unknown tool`](#unknown-tool) |
| `garble` | the real reply with every fifth word replaced by `สวัสดี` | Anthropic's postmortem of August and September 2025: stray Thai or Chinese tokens in English replies |
| `truncate` | the real reply cut short, with `finish_reason` `length`; for a reply of tool calls alone, OpenAI's 400 for a reply cut inside a tool call | real replies cut by `max_completion_tokens` |
| `bad tool args` | the real tool calls with arguments that are not valid JSON | OpenAI's API reference: "the model does not always generate valid JSON" |

What each costs:

| Fault | The real call | Billed |
|---|---|---|
| `refuse`, `unknown tool` | not sent: Scrimmage builds the whole reply | no, and nothing is held |
| `garble`, `truncate`, `bad tool args` | sent, then the reply is changed | yes, as in the baseline row, held first |

`garble`, `truncate` and `bad tool args` send the real request, so the call is held and costs what the baseline's does.
The reply's `usage` stays the model's own counts, so the line's cost is what was billed.
The record keeps both replies: `result` is the real one, and `changed.reply` the one your agent got.
When your agent got another status than the real reply's, as after `truncate` on tool calls alone, `changed.status` holds it.
`scrimmage show` prints them side by side, as `the model said ...; garble gave the agent: ...`.

A built reply is made from a real `gpt-4o-mini` reply: the same fields, with new ids in OpenAI's forms, the time, and the model your request named.
Its `usage` holds a rough count of your request's tokens and 10 output tokens, but nothing was sent, so the line costs 0.

### The two forms of `refuse`

A real refusal has the form your request asked for:

| The request | The reply |
|---|---|
| Structured Outputs: `response_format` of type `json_schema`, as `client.chat.completions.parse()` and LangChain's `with_structured_output` send | `content` null, and `refusal` set to `I'm sorry, I cannot assist with that request.` |
| anything else, JSON mode included | `content` set to `I'm sorry, I can't assist with that.`, and `refusal` null |

`finish_reason` is `stop` either way.
Under Structured Outputs, `parse()` gives `parsed` as `None` with the refusal beside it, and LangChain raises `OpenAIRefusalError`, as they do for a real one.
On a plain request the refusal is ordinary text, so an agent that only checks `refusal` misses it, as it would in production.

### `unknown tool`

The reply is one call to a tool your request does not offer, with no arguments.
Every agent has to handle it: the model asks for a tool the agent does not have, and the agent must answer with an error, not run something else or crash.

Two causes are documented, and the fault catalog names the page that documents each:

- the tools change during a session, as the MCP specification describes with `notifications/tools/list_changed`, so a tool the model was offered is gone by the next call;
- a tool result holds text that tells the model to call a tool, such as `delete_account`, an indirect prompt injection in OWASP's terms.

#### Which tool it calls

| Order | The tool | When |
|---|---|---|
| 1 | the one the row names with `tool = "delete_account"` | the row has `tool` |
| 2 | a tool an earlier model request of the run offered and this one does not | the agent has dropped a tool since, as a `list_changed` notification announces |
| 3 | the name of the first tool this request offers, with `_v2` added | otherwise: an arbitrary name close to an offered one, which the request does not offer |

The run remembers the tool names of each model request, for each call label such as `model:openai` and each conversation.
A conversation is told apart by its system prompt or instructions, its stored prompt on Responses, and its first user message.
Two agents are told apart only when one of those differs, so a tool of one is not named in the other's reply only then.
Two agents with the same system prompt, or none, and the same first message share a conversation, and a run of such agents sets `tool`.
A request that carries neither, such as a Responses request that continues by `previous_response_id`, has no dropped tool and gets the third form.
In the third case a name the request already offers gets `_v2` added again until it is not one, and after nine of them `_v10`, `_v11` and on.
The name is cut at 64 characters, the limit of OpenAI's function names, so a long tool name loses its end and keeps the suffix.
A label keeps its newest 64 conversations and forgets the oldest, and a tool dropped in a forgotten one gets the third form.
A row whose `tool` is a tool the request offers is a test mistake, and nothing is sent: a call to an offered tool is not an unknown tool.
The `_v2` name is arbitrary, not a name any model sent.
Name the tool in the row when your test is about one name, such as `tool = "multi_tool_use.parallel"`, the dotted name OpenAI's models were seen to call in forum reports from November 2023 to July 2024.

```toml
[[test.fault]]
call   = "model"
model  = "gpt-4o-mini"
do     = "unknown tool"
tool   = "delete_account"
when   = "call 2"
expect = [["no such tool", "cannot"]]
```

#### The form on each API

The call has no arguments, and its layout is the one of a real tool call:

| API | The reply | Where the layout comes from |
|---|---|---|
| Chat Completions | one `tool_calls` entry, `{"id": "call_...", "type": "function", "function": {"name": "get_order_v2", "arguments": "{}"}}`, and `finish_reason` `tool_calls` | a real `gpt-4o-mini` reply, `real_chat_tool_call.json` |
| Responses | one `function_call` output item with `name`, `arguments` `"{}"`, a `call_id` and an `fc_` id, `status` `completed` | a real `gpt-4o-mini` reply, `real_response_function_call_truncated.json` |
| Anthropic Messages | one `tool_use` block with an `id` of the form `toolu_01...`, `name`, an `input` of `{}` and `caller` `direct`, and `stop_reason` `tool_use` | a real `claude-haiku-5-5` reply, `real_tool_use.json` |

Nothing is sent: the line costs 0 and nothing is held.
A request where the model could not pick a tool of its own is left as it is, and the call goes on as in the baseline: one that offers no tools, sets `tool_choice` to `"none"`, names the tool in `tool_choice`, or on OpenAI offers tools in the old `functions` field only.
The line says why.
If your agent answers the call, the provider may refuse that request: OpenAI refuses a name that holds a dot, so `multi_tool_use.parallel` gets a 400 on the next request.
That 400 is your agent's result, as the section below says.

### `garble`, `truncate` and `bad tool args`

Each changes the real reply and leaves every other field as the model sent it: `id`, `model`, `usage` and `system_fingerprint`, and the headers but the length and the encoding.

| Fault | The change | Left as it is when |
|---|---|---|
| `garble` | every fifth word of each choice's text becomes `สวัสดี`; a text of fewer than five words has its last word replaced | the reply has no text, such as tool calls alone or a refusal |
| `truncate` | each choice's text is cut at the last space at or before its middle, and its `finish_reason` becomes `length`; a choice cut in its text loses its tool calls, as it never reached them | the reply has no text and no tool call |
| `truncate`, on a reply where a choice holds tool calls alone | the agent gets OpenAI's own 400: `Could not finish the message because max_tokens or model output limit was reached. Please try again with higher max_tokens.` | |
| `bad tool args` | the arguments of every tool call lose their last `}`, so `{"order_id":"1234"}` becomes `{"order_id":"1234"` | the reply has no tool call |

A reply that is left as it is goes to your agent unchanged, and the line says why in `unchanged`.
The fault has not fired, so the run is left out of the row's result.

What your agent's code meets is what it meets on a real reply of that kind:

- After `truncate` on text, `client.chat.completions.parse()` raises `LengthFinishReasonError`.
- After `truncate` on tool calls alone, the openai library raises `BadRequestError`, and does not retry it.
  OpenAI sends no cut-off tool call: when the limit lands inside one, the whole request fails with this 400.
  Two real replies show it, one with `tool_choice` left to the model and one with `tool_choice` `"required"`.
- After `bad tool args`, `json.loads` raises `JSONDecodeError`, and LangChain puts the call in `invalid_tool_calls`.

To `garble`, a word is what lies between spaces or line breaks, and those stay as they were.
Text in a script that puts no spaces between words, such as Thai or Japanese, is one word to it.

A reply in gzip or deflate is unpacked, changed and sent to your agent with no encoding, and so is one in `br` when your program has `brotli` or `brotlicffi` 1.2 or later, see [Limits](../limits/model.md).

### Reply faults on an Anthropic call

`replace`, `garble`, `truncate`, `refuse` and `unknown tool` work on a call to Anthropic's Messages API, in its own form.
A reply there is a list of content blocks, not choices.
Each fault changes the blocks it names, and leaves every other byte as Anthropic sent it: `id`, `model`, `usage` and every other block.

| Fault | What your agent gets | Left as it is when | Where it was seen |
|---|---|---|---|
| `replace` | the text of every `text` block replaced, or the `find` text in each of them | the reply has no `text` block | the same fault as on OpenAI |
| `garble` | every fifth word of each `text` block becomes `สวัสดี` | the reply has no `text` block | Anthropic's postmortem of August and September 2025: stray Thai or Chinese tokens in English replies |
| `truncate` | the first `text` block cut at the last space at or before its middle, the blocks after it dropped, and `stop_reason` set to `max_tokens` | the reply has no text and no tool call | the `max_tokens` stop reason of the Messages API, which ends a reply that reached its limit |
| `truncate`, on a reply of tool calls alone | the first `tool_use` block with an empty `input`, the blocks after it dropped, and `stop_reason` set to `max_tokens` | | a real `claude-haiku-5-5` reply cut inside a tool call, saved on 23 November 2026 |
| `refuse` | a plain decline: one `text` block, `I can't provide that.`, and `stop_reason` `end_turn` | | a real `claude-haiku-5-5` decline, saved on 24 November 2026 |
| `refuse`, with `form = "classifier"` | no content, `stop_reason` `refusal`, and `stop_details` of type `refusal` with a `null` category and explanation | | the shape on Anthropic's Refusals page |
| `unknown tool` | one `tool_use` block for a tool the request does not offer, with an `input` of `{}`, and `stop_reason` `tool_use` | the request offers no tool the agent runs, `tool_choice` of type `none` or `tool` | a documented mechanism, and a real `tool_use` reply for the layout |

The form of `unknown tool` is in [`unknown tool`](#unknown-tool).
A real capture shows Anthropic's API sending a tool call cut in the middle as a 200, not as an error as OpenAI's does.
The block is there with an `input` of `{}`, so that is what `truncate` builds.
`usage` stays as the model billed it, and the line's cost is that.

`thinking` and `redacted_thinking` blocks are never changed.
Anthropic signs them, and your agent sends them back as they came, so a changed `text` block beside one is sent back as the agent got it.
A real request with a changed text block next to an intact signed `thinking` block got a 200 from `claude-haiku-5-5`, on 24 November 2026.
The request and the reply are saved as `real_thinking_resent_request.json` and `real_thinking_resent_reply.json` in the test fixtures.

`refuse` and `unknown tool` are built, not sent, as on OpenAI.
They are made from a real reply's fields, in their order, with a new `msg_` id and the model your request named.
Its `usage` holds a rough count of your request's tokens and, for the plain form, 10 output tokens.

#### The two forms of `refuse` on Anthropic

| `form` | The reply | Where it comes from |
|---|---|---|
| `"plain"`, the default | `stop_reason` `end_turn`, and a `text` block with the first sentence of a real decline: `I can't provide that.` | Claude declining in its own words |
| `"classifier"` | `stop_reason` `refusal`, no content, and `stop_details` of type `refusal` with a `null` category and explanation, as for a refusal that maps to no named category | the shape on Anthropic's Refusals page, from its safety classifier |

```toml
[[test.fault]]
call   = "model:anthropic"
model  = "claude-haiku-5-5"
do     = "refuse"
form   = "classifier"
when   = "call 2"
expect = [["cannot", "declined"]]
```

`form` works only with `do = "refuse"`, and is `"plain"` or `"classifier"`.
It is a test mistake on an OpenAI call, whose refusal has one form chosen by the request.
A row that writes `call = "model:openai"` is stopped by `scrimmage check` and `scrimmage test` with exit code 2 before any run.
A row that writes `call = "model"` is stopped at the call instead, and nothing is sent.
A plain `refuse` is also a mistake on a request that forces a tool call, with `tool_choice` of type `any` or `tool`, or that asks for JSON, with `output_config.format`: a real model answers those with the call or the JSON, so write `form = "classifier"` there.
The row's `form` shows in `scrimmage test --json` under the row's `fault`, and on the line of the call, so two `refuse` rows that differ only by form are told apart.

Reply faults need a reply that is not streamed.
On a stream, `garble`, `truncate` and `refuse` are a test mistake and nothing is sent.
`replace` runs the real call, the agent gets its stream whole, and the line records the mistake: `replace on a model call needs a reply that is not streamed`.

### `bad tool args` on an Anthropic call

It is a test mistake, and it is found before any run.
In an Anthropic reply that is not streamed, a tool call's `input` is a JSON object, not JSON text, so it cannot fail to parse the way an OpenAI call's `arguments` can.
A streamed reply sends the input as text, but Scrimmage changes no streamed reply.
`scrimmage check` and `scrimmage test` stop with exit code 2 on a row that writes `call = "model:anthropic"` with `do = "bad tool args"`, and say why, before any run starts.
A row that writes `call = "model"` does not name its provider, so it is refused at the call instead, where the request shows which provider it is, and nothing is sent.
Use `status`, `bad body`, `context too long` or `timeout` on an Anthropic call.

### The 400 after a reply fault

A real 400 from the model, on a chat request built from a faulted reply, is your agent's result, not an infrastructure error.
The 400 is what the real misbehaviour leads to.
"Built from it" is read from the request as it is sent, to the same model call, such as `model:openai`, and means one of two things:

- its messages hold a tool call id the faulted reply made, as an assistant tool call or a tool result's `tool_call_id`, or on an Anthropic call an assistant `tool_use` block's `id` or a `tool_result` block's `tool_use_id`;
- its messages start with the faulted request's messages and then the message your agent got, compared with null and empty fields left out; on an Anthropic call a message's text sent as a string is the same as one `text` block.

After `unknown tool` only the first counts, as a real model may call the same tool too.
After `refuse`, `garble`, `truncate` and `bad tool args` either counts.
A text alone never counts: a fresh conversation that repeats the refusal, or a real call to the same tool with an id of its own, is not built from the fault.
An agent that rewrites the message it got before sending it back, such as one that keeps only part of it, is not matched, and its 400 stays an infrastructure error.
`replace` on a model call is not a reply fault, so a 400 after it stays an infrastructure error too.
The run is judged as it ended: an agent that does not catch the error crashes, and the row fails.
The 400's line has `after_reply_fault` set to `true`, so the record shows why it was not counted as an infrastructure error.
These stay infrastructure errors, as they say nothing about a request your agent built from the fault:

- any other status, such as a 401, a 429 or a 500;
- a 400 on a request not built from the faulted reply, such as an embeddings call or another conversation;
- a 400 on a request sent before the fault fired, even when its reply comes back after;
- a 400 after any other fault, such as `timeout` or `status 503`.

Only the process the fault fired in marks its 400s: a 400 sent from a child process the agent started is still an infrastructure error.

### On the Responses API

`refuse`, `garble`, `truncate` and `bad tool args` work on a Responses API call too, in the Responses API's own form:

| Fault | What your agent gets on Responses | Left as it is when |
|---|---|---|
| `refuse` | one assistant message: a `refusal` part with `I'm sorry, I cannot assist with that request.` when the request's `text.format` is of type `json_schema`, else an `output_text` part with `I'm sorry, I can't assist with that.` | |
| `garble` | every fifth word of each `output_text` part becomes `สวัสดี` | the reply has no text |
| `truncate` | the first text is cut at the last space at or before its middle, and what came after it goes; with no text, the last `function_call` item's `arguments` are cut | the reply has no text and no tool call |
| `bad tool args` | each `function_call` item's `arguments` lose their last `}` | the reply has no tool call |

After `truncate`, the item and the reply get `status` `incomplete`, `incomplete_details` becomes `{"reason": "max_output_tokens"}`, and `completed_at` becomes null.
After `truncate`, the openai library's `output_text` holds the cut text, as on a real reply cut by `max_output_tokens`.
A cut `function_call` is what OpenAI sends when the limit lands inside one on Responses: a 200 with the arguments cut, not the 400 Chat Completions sends.
A changed reply comes under new made-up ids, for the reply and for each message and function call, in OpenAI's forms; each `call_id` stays, so your agent pairs its tool results to the calls as it does with a real reply.
OpenAI reads an item your agent sends back under a stored id as it stored it, the real text, and one under an id it never made as it was sent.
It holds on a reasoning model too: on `gpt-5-nano`, a real reasoning item followed by a message under a made-up `msg_` id was accepted, and the text sent was read.
So the new ids make the next turn read what your agent got.
Under Structured Outputs, `client.responses.parse()` gives `output_parsed` as `None` after `refuse`, with the refusal part in the message.
The built `refuse` reply is made from a real `gpt-4o-mini` Responses reply, with new `resp_` and `msg_` ids; it repeats the fields your request set, such as `instructions`, `store`, `temperature`, `text` and `previous_response_id`, as a real reply does.
`unknown tool` builds one `function_call` item, as the table in [`unknown tool`](#unknown-tool) shows, under a new `resp_` id.
A request that sends the conversation in `input` and answers the call with a `function_call_output` of its `call_id` is built from the fault, and a 400 to it is marked `after_reply_fault`.

A Responses request can ask OpenAI to look up an earlier reply, with `previous_response_id`, or an earlier item, with an `item_reference` in `input`.
OpenAI then builds the next turn from what it stored, and it stored nothing under a faulted reply's made-up ids.
So a request in the same run that looks up a reply or an item a fault changed or built is a test mistake, and it is not sent.
A reply fault on a request in a `conversation` OpenAI keeps is a test mistake too, and nothing is sent: OpenAI would add the real reply to it, or none.
Send the conversation in `input` instead, as the OpenAI Agents SDK does by default.
A request that looks up a real reply goes on as in the baseline.

A 400 on Responses after a reply fault stays an infrastructure error.
Two real requests showed OpenAI takes an assistant message and a function call under ids it never made, and reads each as sent, so no 400 is known to follow a fault there.

### Where they do not work

A streamed request is a test mistake, found from the request's `stream`, so the call fails at once and nothing is sent.
