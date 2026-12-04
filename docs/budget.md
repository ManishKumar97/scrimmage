# The budget

This page covers the spending limit of a test: `max_cost_usd`, how a call is held and settled, and what happens when calls wait or are refused.
The prices a call is held and settled at are on the [Prices](prices.md) page.

## Keep a budget

Every test has a budget for the whole run of `scrimmage test`.
It is $5 unless you change it:

```toml
[agent]
max_cost_usd = 0.50
```

A fault row can cost far more than the baseline, such as an agent that retries a failing write in a loop.
`run_timeout` ends a looping run, and `max_cost_usd` caps the whole test.

Before each model call, Scrimmage holds an estimate of what the call could cost: its input at the full input price, or at the dearest cache-write price its API allows if that is higher, plus its `max_tokens` (or `reserve_output_tokens`, 4096 by default) at the output price,
times `n` on Chat Completions, which bills the output of every choice.
After the call, the real cost from the reply replaces the hold.
In one process, the replacement reaches the runner before the next call is checked, so a program that makes one call at a time in one process is checked against what its calls cost.
A call that finished in another process can still count at its hold for a moment; see [A call can cost more than its hold](limits/budget.md#the-budget).
Scrimmage reads it from the reply's usage, after undoing `gzip`, `deflate` or `br`; for `br` it uses your program's own `brotli` or `brotlicffi` 1.2 or later, which is also what makes httpx ask for `br`.
So calls at once cannot together pass the limit while each costs no more than it held.
A call can cost more: a reply with no output limit that writes more than `reserve_output_tokens`, or an input with more tokens than the estimate, such as an image.
Then the limit can be passed by what the calls cost above their holds, added together; see [A call can cost more than its hold](limits/budget.md#the-budget).
The real cost prices the input tokens the provider served from its prompt cache at the cached price, as OpenAI bills them.

A model call the provider refused before the model ran settles at $0 and gives its hold back, because providers do not bill such a call.
That is a reply with no usage block from OpenAI's or Anthropic's own host, with status 401, 403, 404, 413, 422 or 429, or a 400 whose error is an `invalid_request_error` that is not about the output.
For OpenAI that 400 must carry an error `code`, and Anthropic's carries none.
Its record line has `cost_usd` 0, `cost_estimated` false and `not_billed` set to `rejected`, and its `tokens` are all 0.
It does not count toward `max_cost_usd`, and the text report and `--json` say how many calls were not billed, as `not_billed_calls`.
Anything else stays an estimate: a 400 that cannot be told from one sent after the model ran, such as an output limit reached, a 408, 499, 500, 502, 503, 504 or 524, a 200 with no usage, and every error from a gateway you list under `model_hosts`, whose errors follow its own rules.
A reply that carries a usage block is priced from it, whatever its status.

To turn the budget off on purpose:

```toml
max_cost_usd = "none"
```

### When calls in flight hold the budget

A hold can be much larger than what the call costs.
On `gpt-4.1`, 4096 output tokens at $8 a million hold about $0.033, so three calls in flight hold all of a $0.10 budget while almost nothing is spent.
A call that needs room then waits for the others to finish and give back what they did not use:

| Money spent plus this call | Spent, held and this call | What happens |
|---|---|---|
| over the limit | any | refused at once: waiting cannot help, as spent money never comes back |
| within the limit | within the limit | the call goes ahead |
| within the limit | over the limit | the call waits for calls in flight to finish, then goes ahead |

A waiting call takes a ticket and asks again when the runner says to.
The first in line asks again within a quarter of a second, and each call ahead adds a twentieth of a second, up to 2 seconds, with some random spread so calls that started together do not ask together.
So 100 waiting calls ask about 100 times a second, not 400, and the runner stays quick to answer the calls that finish.
Tickets are served in the order they came, so a large call is not starved by a stream of small ones.
A call is granted when it fits along with every call ahead of it in line, so many calls that all fit go ahead together.
An async call waits on its event loop, not on a thread, so asyncio's threads stay free for other work, such as looking up host names.
How long a call waits depends on whose calls hold the room:

| The holds in the way | The longest wait | Why |
|---|---|---|
| this run's own calls would keep it out even if every other run finished | 30 seconds, or half the time the run has left, if that is less | the run may be waiting on itself |
| other runs' calls | until 10 seconds before this run's `run_timeout`, or a tenth of it, if that is less | the other run's own time limit ends its holds |
| a run that has ended | no wait: refused at once | that hold can never be given back |

If the call is still held out then, it is refused and the test stops with exit code 2.
The time a run has left counts from when Scrimmage started its program, as `run_timeout` does.
A slow start-up before the SDK loads, such as `uv run` on a cold cache or a setup script, uses up part of that time, so the wait still ends before the run is stopped.
A run waits on itself when a hold cannot end until the waiting call returns.
A stream the agent keeps open across a second call does that, and so does a stream it stopped reading without closing: each keeps its hold until it is closed, or the run ends.
Close a stream, or read it to its end, before the next call.
A run that holds nothing is never said to wait on itself.
When money already spent leaves less than one call's hold, whatever is held, the refusal says so with the spent money, what is left, the call's hold and the limit.
The fix is to raise `max_cost_usd`, or to hold less per call: lower `max_tokens` on the call, or `[agent] reserve_output_tokens` when the call sets no `max_tokens`, or set `[agent] max_reply_tokens` or `[agent] hold_output_tokens`.

The refusal says what the call could cost, what was spent, which calls held the rest, with their run, their label and what each held, and how long it waited, in seconds in the text and as `waited_ms`, milliseconds, in the record.
When spent money cannot cover a call, the call is refused at once.

| How a run ends | When |
|---|---|
| "budget reached" | money spent reached the limit |
| "not reserved" | the call could not fit, though money spent had not reached the limit: the money left was too little, or calls in flight held it |

The table's last line says what the test spent, and a `test mistake:` line says why the test stopped.
Each case prints one of these lines:

**Money spent reached the limit.**

```text
the budget of $0.1 was reached: $0.1003 was spent, so the test stopped
```

**A call could not fit because money spent leaves less than one call's hold.**

```text
a model call could not be reserved: what is left of the budget is less than one call's hold: $3.2431 is spent of $4, so $0.7569 is left, and this call's hold is $0.7760; raise [agent] max_cost_usd, set max_tokens on the call, lower [agent] reserve_output_tokens (4096), or set [agent] max_reply_tokens (limits every reply, keeps the cap hard) or [agent] hold_output_tokens (holds less, lets a longer reply pass the cap), so the test stopped
```

**A call would fit on spent money, but calls in flight hold the rest.**

```text
a model call could not be reserved: it could cost up to $0.0331, $0.0500 was spent and $0.0800 was held by calls in flight, of a budget of $0.1, so the test stopped; ...
```

**A call waited for calls in flight and still could not fit.**

The same, with the holds named, such as `(model:openai in run-3f2a $0.0331)`, and `after a wait of 30s for calls in flight`.

**One call's hold alone is above the whole limit, and the request set no `max_tokens`.**

```text
a model call could not be reserved: one call's hold, $0.0589, is above the whole budget, $0.05, so it can never fit; set max_tokens on the request, lower [agent] reserve_output_tokens (4096), set [agent] max_reply_tokens (limits every reply, keeps the cap hard) or [agent] hold_output_tokens (holds less, lets a longer reply pass the cap), or give a higher --max-cost-usd (or [agent] max_cost_usd)
```

**The same, when the request set its own `max_tokens`, as every Anthropic request does.**

```text
a model call could not be reserved: one call's hold, $0.0589, is above the whole budget, $0.05, so it can never fit; the request's max_tokens (100) sets its output hold: lower max_tokens, set [agent] max_reply_tokens (limits every reply, keeps the cap hard) or [agent] hold_output_tokens (holds less, lets a longer reply pass the cap), or give a higher --max-cost-usd (or [agent] max_cost_usd)
```

**The same, when `[agent] hold_output_tokens` cut the output hold.**

```text
a model call could not be reserved: one call's hold, $0.2458, is above the whole budget, $0.05, so it can never fit; its output hold was cut to [agent] hold_output_tokens (16384) tokens and is still too big: lower hold_output_tokens, or give a higher --max-cost-usd (or [agent] max_cost_usd)
```

A run killed while one of its calls holds money, such as one that ignored SIGTERM, leaves that hold in place, as the call may have been sent.
It counts as spent from then on: a call it keeps out is refused at once, and the refusal names it as `left by run-3f2a, which ended while still holding`.
The report then warns: `warning: run-3f2a ended with model:openai still holding $0.0331 of the budget`.

## Two calls the hold gets wrong

A hold is only as good as the output limit the call states.
Two real agents show the two ways it goes wrong:

| The call | The hold | What goes wrong |
|---|---|---|
| sets no output limit, as LiteLLM does in tau-squared | `reserve_output_tokens`, 4096 by default | a reply that writes more costs more than its hold, so calls in flight can pass `max_cost_usd` |
| sets a huge limit, as LangChain Deep Agents does with `max_tokens` 128000 on `claude-sonnet-4-6` | the whole limit, about $1.93 for one call | a $0.40 cap cannot start the first call, though the run really costs about $0.05 |

Scrimmage never changes a request unless you ask.
Every call that costs more than its hold is named in the report, with its run, its hold and its cost, and in `over_hold` in `--json`.
A call whose cost arrives after its run's record has closed has no line of its own: it is named as `after the record closed`, from the cost the budget kept, and its cost is in the total.

To keep the cap hard in both cases, set one number for the whole test:

```toml
[agent]
max_cost_usd = 0.40
max_reply_tokens = 4096
```

Scrimmage then sets the output limit of every model call to 4096 tokens when it states none, and lowers it to 4096 when it states more.
That is `max_completion_tokens` on Chat Completions, `max_output_tokens` on Responses and `max_tokens` on Anthropic's Messages.
It limits reasoning tokens too, as providers count them as output.
The provider stops the reply at that limit, so a reply can never cost more than its output hold.
The input is still an estimate, 4 bytes a token, so a call can pass its hold on input, such as one with an image link, a `previous_response_id` or conversation the provider adds, Chinese, Japanese or Korean text, or a provider's own tool prompts, and the report names it.
The hold falls to the output limit as well, so a small cap can start the call.

What it costs the agent:

- A reply longer than the limit ends there, with a finish reason of `length` or `max_tokens`, so the agent sees a cut-off reply.
  Choose a limit above what your agent really writes.
- The report says how many calls were limited: `3 model calls had the output limit set or lowered to 4096 tokens by [agent] max_reply_tokens, so a reply can end there`.
  The record line of each carries `output_limited`, and its `args` still show the request as the agent sent it.
- Only the output limit changes.
  The other fields keep their order and values, and the output limit is no part of the prompt a provider caches, so prompt caching is unaffected.
  The JSON is written again without spaces between fields, as a JSON parser reads it: a body that names a key twice is sent as it is, and so is a body that cannot be written again.
- Anthropic's `thinking.budget_tokens` must stay below `max_tokens`.
  When `max_reply_tokens` would lower `max_tokens` to or under the thinking budget, the call is refused before it is sent, with the reason `output_limit` and a message naming both numbers.
- Choose a value at or below the smallest maximum output of the models the agent uses: Scrimmage knows no per-model maximum, so it does not clamp.
  A `max_completion_tokens` above a model's maximum, such as 16384 for `gpt-4o`, turns a working call into a 400.
- A gateway behind `model_hosts` must accept `max_completion_tokens` on Chat Completions: some reject it or ignore it, and an ignored limit gives no bound.
- A limit the request sets that is no valid count, such as 0, a string or `null`, is left as it is, and the API answers it.
- A body that cannot be written again, such as a lone surrogate or a number too large for a float, is sent as it is, and so is a body whose object names a key twice.
- A limit past the largest count the API reads, such as one of 400 digits, is the agent's own and is left as it is.
- A gateway that signs the request body, with an HMAC or AWS SigV4, refuses the call, as the rewritten body does not match its signature.
  Do not set `max_reply_tokens` behind such a gateway; set `max_tokens` in the agent instead.
- It applies only while `max_cost_usd` is set: with the budget off, nothing is held and nothing is changed.
- A call with no limit to a path that is neither Chat Completions nor Responses, such as embeddings, is not changed.
- A request body Scrimmage cannot read, such as a compressed or streamed one, is not changed, and is held as it is without `max_reply_tokens`.

What to do in each case:

| Your agent | Do this |
|---|---|
| sets no output limit | set `max_reply_tokens` to the most a reply should write, or set `max_tokens` in the agent; otherwise read the `over_hold` lines |
| sets a huge limit | set `max_reply_tokens` to what it really writes, or lower the limit in the agent |
| sets a sensible limit | nothing; the hold is already close to the cost |

To hold less, set `max_tokens` on the call, set `max_reply_tokens` or `hold_output_tokens`, lower `reserve_output_tokens`, or lower `parallel`.

## Holding less without changing the request

`max_reply_tokens` changes the request and keeps the cap hard: the provider stops every reply at the limit, so no call can cost more than its hold.
`hold_output_tokens` changes only the hold and makes the cap soft: the request goes out as the agent wrote it, and a reply longer than the hold can pass `max_cost_usd`.
Use `max_reply_tokens` when the agent's replies are short enough to cut at a limit you choose.
Use `hold_output_tokens` when you must test the agent exactly as it ships, such as one that asks for 128000 output tokens and writes a few thousand.

```toml
[agent]
max_cost_usd = 0.50
hold_output_tokens = 16384
```

A call is then held for at most 16384 output tokens, whatever it asks for, so a $0.50 cap can start a `claude-sonnet-4-6` call that asks for 128000 (the hold falls from about $1.93 to about $0.26).
With `max_reply_tokens` also set, the request is lowered first and the smaller number holds.
The setting is off unless you set it, and while it is off the budget is exact.

A call that writes more than its hold is counted at its real cost, once the reply arrives, and named in the report and in `over_hold` in `--json`.
The next call is then checked against what was really spent.
A call whose request asks for more output tokens than the setting is held for less than it can bill.
Such calls run one at a time, first come first served: while one is in flight, the next waits in line, as for a busy budget, and goes when the first settles.
With `parallel` above 1 they queue across all the runs of the test, not only within one run, and waiting uses the run's own time.
A call that waits past its run's time limit is refused, and the test stops.
A call that waits behind its own run's open under-held call is refused after 30 seconds, or half the time the run has left, with a message that says so.
That covers a stream left open and two such calls made at once in one run, by threads or async code, even when the first would have finished: within one run, these calls must be made one after another.
When replies are long, set `max_reply_tokens`, or `parallel = 1`.
Calls whose request asks for no more than `hold_output_tokens` are held in full and run at once, as they do without the setting.
So the worst case from this setting is one call's overshoot, and a request that sets no limit is still held at `reserve_output_tokens`, as above: (the output tokens it can bill - `hold_output_tokens`) x the output price.
For `claude-sonnet-4-6` at $15 per million output tokens, `max_tokens` 128000 and a hold of 16384, that is 111,616 x $15 / 1,000,000, about $1.67 above the cap.
The next call is then checked against what was really spent, so the test stops.
A Chat Completions call that asks for `n` choices can bill `n` times its limit, and the overshoot is counted on that total.
The setting caps the request's own limit.
An Anthropic request with fallbacks can run one attempt for each entry, and an entry that names no `max_tokens` can bill the request's limit, so multiply the overshoot by the number of attempts.
An entry that names a larger `max_tokens` is held at its own.
Thinking tokens count toward the reply, so an agent that thinks a lot passes its hold more often.
Use `max_reply_tokens` to make the overshoot zero.
The report counts the calls held this way, and `--json` has the count as `output_held_calls`.
`scrimmage init --probe` writes `hold_output_tokens = 16384` when the probe sees a request for more than 16384 output tokens.
It cannot tell from the code alone, as a framework or a model profile sets `max_tokens`, so without `--probe` it writes nothing.

Example: [A budget that stops a looping agent](examples/budget.md) reaches its cap and shows a model with no price refused.
