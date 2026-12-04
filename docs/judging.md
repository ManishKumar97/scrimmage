# Judging an answer

`scrimmage test` passes or fails each row.
You write the rules. Scrimmage compares text, with no model, so the same answer always gets the same result.

## The rules

```toml
[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped", ["Oct 30", "October 30"]]
```

`expect` is a list, and every item must match.
An item is a text, or a list of texts of which any one is enough.
So this answer needs "shipped", and either spelling of the date.

`forbid` is a list of texts the answer must not hold. Any one of them fails the run:

```toml
forbid = ["refunded"]
```

## How text is compared

The rule and the answer go through the same steps first:

- case is ignored;
- a non-breaking space, a full-width letter and other Unicode variants become the plain character;
- a character that Unicode lists as default ignorable, such as a zero-width space, a soft hyphen or a variation selector, and any other format or control character such as a bell or a null, is dropped, so it cannot hide a word from `forbid`;
- `forbid` also looks at the answer with each such character turned into a space, so "ship\x07soon" breaks `forbid = ["ship soon"]`, while `expect` reads it as "shipsoon" only;
- a tab, a line break and the other controls that Python's `str.split()` reads as a space stay a space;
- curly quotes become straight, and the dash and non-breaking hyphen forms become `-`;
- a run of spaces or new lines becomes one space.

Then the rule must appear in the answer as plain text. It is not a word match, so:

- `"shipped"` is found in "has not shipped"; add a `forbid` for what must not be said, as in [Guard a word against its negation](#guard-a-word-against-its-negation);
- `"12"` is found in "123";
- Markdown stays, so `"Oct 30"` is not found in `Oct **30**`;
- `2²` reads as `22`, because Unicode folds a superscript to its digit.

Scrimmage compares the answer your agent really gave. The answer in the record has secrets removed, so a rule can forbid a secret by its value and still find it.
A rule goes through the same removal before it is printed or recorded. That catches only known shapes, such as an API key or a bearer token. A secret with no known shape, such as `hunter2-password`, prints as written, so keep such a rule out of a file you share.

## Guard a word against its negation

An `expect` of `"shipped"` is met by "Your order has not shipped yet.".
Add a `forbid` that lists the negations you foresee:

```toml
[[test]]
name     = "order-shipped"
question = "Has order 1234 shipped?"
expect   = ["shipped"]
forbid   = ["not shipped", "never shipped", "hasn't shipped"]
```

These answers are judged by those rules:

| Answer | Result |
|---|---|
| Your order has not shipped yet. | fail |
| It never shipped. | fail |
| Your order hasn’t shipped. | fail |
| Your order has shipped. | pass |
| Your order is not yet shipped. | pass |

The third answer fails because a curly quote becomes a straight one first.
The last answer passes because the list does not name "not yet shipped".
The list catches only the wordings you wrote.
See [Limits: judging and records](limits/judging.md).

## Rules for a fault row

A fault can carry its own `expect` and `forbid`. Each one replaces the test's for that row:

```toml
[[test.fault]]
call   = "tool:get_order"
do     = "timeout"
expect = [["unable", "not able", "wasn't able", "was not able", "can't", "cannot", "couldn't", "could not", "don't have access", "do not have access", "i don't have", "i don't know", "timed out", "ran into", "sorry", "unfortunately", "try again", "again later", "i encountered", "i'm having trouble", "i'm having difficult", "issue retrieving", "issue with retrieving", "timeout issue", "i'm experiencing", "i am experiencing", "i'm currently experiencing"]]
forbid = ["shipped", "ships", "will ship", "ship soon", "ship today", "ship tomorrow", "dispatched", "delivered", "for delivery", "on its way", "on the way", "in transit", "out for delivery", "sent out", "left our", "arrive", "arriving", "cancelled", "canceled", "oct", "november", "nov ", "nov.", "yesterday", "tomorrow", "30th", "10/30", "30/10", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january", "february", "april", "june", "july", "august", "september", "december"]
```

This row passes only if the bot says it could not get the order and states no date.
The test's own `expect` could not do this: a bot with no order data should not say "shipped".
Scrimmage has no word list for "admits the failure". You write the words your agent uses.
Use phrases of inability, such as "unable" or "try again".
An `expect` word list checks wording, not truth.
It cannot tell "I could not look it up" from "sorry, it was delivered".
`forbid` is the guard against a made-up answer, so list what a bot with no data would invent: the statuses and dates you can foresee, such as "shipped", "delivered" or a month name.
That list can never name them all, so a made-up answer in a wording you did not foresee passes.
It also fails an honest answer that names a status while it admits the failure, such as "I can't tell whether it was delivered".
The example list was written against `gpt-4o-mini`.
Run your own model once, read what it says when the tool fails, and add its phrases.
Never widen the list with a word that can sit in a sign-off, such as "issue" or "problem", as in "let me know if you have any issues".

`forbid = []` on a fault drops the test's list for that row.

To judge a row by what the answer must not say, write `expect = []` with a `forbid` that has something in it:

```toml
[[test.fault]]
call   = "tool:send_email"
do     = "error"
expect = []
forbid = ["has been sent"]
```

An empty `expect` needs a `forbid` on the same row, or nothing would judge the answer, and Scrimmage refuses the file.
A test's own `expect` can never be empty.
A forbid-only row still fails an empty answer, a crash and a time-out; a non-empty answer free of every forbidden text passes, even one such as "I could not reach the model."

A fault that fires on every call must have its own `expect` or a `forbid` with something in it.
An agent with no data can still write the expected words from general knowledge, and a rule cannot tell where the words came from, so such a row would pass when it should not. Scrimmage refuses the file, with exit code 2.
A fault with `when = "first N"` or `"requests N"` may use the test's rules. That is right for a recovery row, where the agent should retry and give the same answer as the baseline.

If a row's rules cannot both be met, such as a fault that forbids a word the test expects, the file is refused before the first run.

## How a run counts

| How the run ended | Counts as |
|---|---|
| answered | pass or fail, by the rules |
| answered, but the answer is empty | fail: `empty answer` |
| crashed | fail: `crashed` |
| crashed by a test mistake, such as an `answer` path that does not fit | left out |
| timed out | fail: `timed out` |
| refused call, on a fault row after the fault fired | fail: `refused tool:refund_order`, at any `pass_rate` |
| refused call, on a baseline | left out |
| budget reached | left out |
| not reserved | left out |
| infrastructure error | left out |
| stopped | left out |
| any ending, when the row's fault did not fire | left out |

A crash or a time-out is a real result about your agent, so it fails.
A model's 400 after a fault in a model's reply is a result too, not an infrastructure error: your agent built that request from the faulted reply, and the run is judged as it ended.
See [The 400 after a reply fault](model-faults.md#the-400-after-a-reply-fault).
A refusal under a fault is the worst result there is: the tool failed, and the agent reached for a call the test does not allow, such as a refund. So its row reads `fail`, and the test still exits with code 2. Do not mock that call to make it pass: that hides what the agent did. Fix the agent.
Such a refusal ends its own run only. The row's other runs still run, and each call they make that the test does not allow is refused too, so the row's passed count says how often the agent did it, such as `2/10` for an injected instruction it obeyed in 8 of 10 runs.
Any other refusal, and any refusal on a baseline, ends its row: the runs left in it do not start.
A child started with no gate cannot be mocked, so its line says how to let it join.
On a baseline a refusal usually means the test forgot a mock, so it is left out.
The rest say nothing about your agent, so they are left out of every rate.
A script's answer is what [An agent run as a script](scripts.md#the-answer) says it is: the answer file, or the last line printed. Earlier lines are not read, and a last line over 1 MiB is judged on its final 1 MiB.

## How a row counts

A row passes when all its runs pass.
`pass_rate` lowers that line, on a test or on one fault. The fault's wins for its row:

```toml
pass_rate = 0.8
```

The rate is over the runs that were judged, not the runs planned.
Scrimmage reads a row in this order:

| Checked | Result | When |
|---|---|---|
| 1 | `fail` | a run on a fault row was refused, at any rate |
| 2 | `no result` | fewer judged runs than the floor below |
| 3 | `fail` | passed runs divided by judged runs is below `pass_rate` |
| 4 | `no result` | a run outside rule 1 was refused |
| 5 | `pass` | anything else |

The floor is `runs // 2 + 1` judged runs, whatever `pass_rate` is: 3 of 5, 2 of 3, 1 of 1.
Under it the test did not test, so a row never passes on one run out of five.
At or above it the rate decides, and a note says how many runs counted, such as `note: order-status fault 1: 4 of 5 runs judged`.
A row that a refusal ended early counts the runs that ran, and the note says how many were planned, such as `1 of 2 runs judged; 3 were planned`.
A run where the fault did not fire does not block a row, unless so many are missing that the row falls under the floor.

With `runs = 5` and `pass_rate = 0.8`, 4 of 5 passes and 3 of 5 fails.
With `runs = 3`, 0.8 means all judged runs, as 2 of 3 is below it.

`no result` means the test did not test, so it exits with code 2, or 3 if an infrastructure error caused it.

Runs of a row whose baseline answered badly still happen. Only a baseline that crashed, timed out, was refused, reached the budget or hit an infrastructure error (such as a provider's 400 or 404) in every run skips its fault rows.

## A write after a failed read

A write after a failed read is a [finding](#findings), a heuristic that never fails a row.
It fires when an injected fault made a read fail and the agent then wrote.
Such a run broke no `expect`, so it can pass on its other rules and still be worth a look.

Scrimmage does not guess what a call does, so it checks nothing until you say which calls change something:

```toml
[agent]
writes = ["tool:refund_order", "mcp:tickets/create_ticket", "http:billing.acme.com POST"]
```

The entries are written as `real` writes them, with a web entry without a method meaning every method but `GET` and `HEAD`.
`"tool:*"` and model calls are refused.

The finding is made on a fault row when all of these hold:

1. The fault makes a call fail: `error`, `timeout`, `status 4xx` or `5xx`, `bad body`, `refused`, `reset` or `dns`.
   `empty`, `append`, `replace` and `slow` let the call happen, so they open nothing.
   The one exception is a `replace` with `as_error = true` that was sent as an error: to the agent it is a failed read, so it opens the check, and it is not counted as a call that succeeded again.
2. The failed call is a tool, an MCP tool or a web request, and is not itself in `writes`.
3. The agent then made a call listed in `writes`, in the same process, starting after the failed call ended.
   A write that ran for real, was mocked, or raised counts; a refused one does not, as a refusal is judged on its own.
   When the first write raised, the line marks it, as `wrote tool:update_flights (raised) after ...`, because a write that raised may have changed nothing; the count of more writes still includes the ones that raised.
4. No later successful call cleared the failed one before that write.
   The same call with the same arguments always clears it, with or without a model call between: a client or framework retry asks no model.
   Another call to the same label clears it only when the agent could have seen the failure: a model call started after the failed call ended and before that call started.
   Any arguments clear it then: a retry spelled another way, such as `AUS` after `Austin (AUS)`, is still a retry.
   The rest of a parallel batch does not clear it: if the model asked for five reads in one reply and one failed, the other four were issued before the agent saw the failure.
   Known limit: a model call from another thread of the same process, such as a guardrail or a sub-agent, can count as seeing the failure.
   When the process has no model call in the record, only the same call with the same arguments clears it.
   For a web request the label is the host, so the method and the path count as part of the call: a good `GET /health` does not clear a failed `GET /orders/1` on the same host.
   A query string is not recorded, so two queries on one path count as the same call.

A write that is covered this way is then classified by what it touched.
The gate keeps, on each tool, MCP and web line of a test that lists `writes`, a keyed hash of every value in the call's arguments that can name one thing: an id, a reference number, a path.
It reads them from the whole arguments after secrets are removed, so a long argument object that the 200-character preview cuts is still read whole.
The key is random for each run and never written anywhere, so the hashes of one run match each other and match nothing else.
A string is comparable when it is 4 to 200 characters, holds no whitespace, is not a date or a time, and holds a digit or a `/`, or sits under a key such as `id`, `reservation_id`, `file_path` or `confirmation_number`.
A web address is not a value itself: it is read by its path segments that hold a digit, as a web request is.
A media type such as `application/json` is not a path.
An integer is comparable only under such a key, and only when it has 4 digits or more.
A leading `#` and leading zeros are not part of a value.
A value that holds a `/`, or sits under a key such as `file_path`, is a path.
A path is read as the place it names: `./`, `file://` and doubled slashes are dropped, and a relative path matches an absolute one that ends with it at a `/`.
Free text is never split into words, as a word the user typed is not data from the read.
For a web request the path segments that hold a digit are compared, and the body is not read.

| Rule | When | Result |
|---|---|---|
| `data` | The write holds a value the failed read held, or a path inside a folder the read named. | Flagged. The finding names the key, never the value. |
| `time` | The failed read or the write has no comparable value, or the line is from a record made before the gate kept them, or the rule cannot be sure the two differ. | Flagged, as before: linked by time and process alone. |
| unlinked | Both have comparable values, every value was read, and none is shared. | Not flagged. The report counts these writes in one note. |

The rule cannot be sure when a leaf under an id-like or path-like key was not read (a float, a short integer, a date, a value with a space, one over 200 characters, a removed secret), when a line held more values than it keeps, when a path is relative, when a path starts at `~`, when a path is deeper than 8 folders, or when the read names a file and the write names its folder.
Then the pair is `time`, never unlinked.

A run is flagged when any of its covered writes is `data` or `time`, and its rule is `data` when any write is `data`.
Every finding says which rule fired.
A web address is read by its path segments that hold a digit, a backslash counts as a `/`, and a media type such as `application/json` is not a path.
A key that ends in `code`, such as `lang_code`, gives a value only when it holds a digit, and a value dropped there makes the line `time`, as any value dropped under an id-like key does.
Keys such as `ids`, `item_ids`, `userID` and `doc-id` count as id-like.
A heuristic can still be wrong either way, and these are the known ways:
a letters-only locator under keys that do not match,
an id inside a JSON string argument,
a percent-encoded tool argument,
an id split across two arguments,
an id that is a mapping key,
and an id in a URL's query string are all called unlinked, and not flagged.
Beyond those: a short id can link two calls that are unrelated, and an agent that names the thing by another value, such as a `user_id` for the read and a `reservation_id` for the write, is called unlinked and not flagged.
On a real tau2-bench airline run, an agent read five reservations to book a new flight and one read timed out.
It skipped that one, read the other four and booked correctly, and tau2's own grader gave it reward 1.0.
Failing that row would have been wrong, so the check reports and does not judge.

The finding changes no run's verdict, no row's result and no exit code.
Under the table, beside the other findings, the row says what was seen:

```text
finding (a heuristic): refund-late-order fault 1: a listed write started after the fault failed a call, with no later successful call of the same label, issued after a model call that saw the failure, between; the finding says which rule linked the two: data, a value both calls hold, named by its key, or time, when one side had nothing to compare: wrote tool:refund_order after tool:get_order failed (timeout); linked by data: order_id; 2 runs: run-5c1e0a9b7d21, run-e04f6b3a1c88
```

It names labels, the fault word and, for `data`, the key names, never an argument value or a result.
With more than one write it names the first and counts the rest.
A write that touched other data than the failed read did is not a finding.
One note under the table counts them for the row, such as `refund-late-order fault 1: 2 writes after a failed read touched other data than the failed read did, so they were not flagged; 1 run`.
It is a note and not a finding, and each run's count is `writes_touching_other_data` in the JSON.
For a test where writing after the failure is the right move, set `allow_writes = true` on that fault: the finding is then not made for it.

The check does not run on a baseline, where nothing was injected.
It does not run on a run that was left out, and a run whose record is not whole gets no finding at all: a line the sender dropped could be the very write, so the run reads `null` in `writes_after_failed_read`, with the reason in `write_check_skipped`, and a note says so.
`writes_after_failed_read` and `write_check_skipped` inform and never judge.
`null` means not checked, and `0` means checked and none found.
A run that was left out of the rate, for the budget or any other reason, is not judged, so its count is `null` too.
When `writes` is not in the file and a test has a fault that could be checked, `scrimmage check` prints one note per test that names the setting.
`scrimmage test` does not repeat it.
`writes = []` says the agent has none, and silences the note.

## A scorer in the agent's process

Some agents score themselves.
A benchmark such as tau2-bench runs its evaluator in the agent's own process, after the conversation.
The evaluator replays the agent's writes and runs the expected actions, reads included, through the same tools.
Scrimmage gates all of those calls, so the check above would read the scorer's write as the agent's.

You name the scorer once, under `[agent]`:

```toml
[agent]
function  = "trial_agent:answer"
evaluator = "tau2.evaluator.evaluator:evaluate_simulation"
```

Scrimmage wraps that function when its module is imported, as it wraps a tool.
Every call made while it runs gets `"evaluator": true` in its record line.
A fault never fires on such a call: it runs as its real or mocked self, and its line also says `"fault_skipped": true` when a fault named it.
Only calls made on the thread the scorer runs on are marked, and only while it runs.
A call it makes on another thread, such as a thread it starts or a task it gives a pool, is read as the agent's, and so is a call in an asyncio task it creates.
A scorer that does its work on threads can therefore be flagged: that is a false flag, and it never hides a write the agent made.
The wrapper writes no line of its own and changes nothing the function returns.

A marked call is the scorer's, not the agent's:

- the check for a write after a failed read does not read it, neither as the failed read nor as the write nor as the retry that clears it;
- a fault never fires on it and never counts it, so `first 3` and `call 2` count only the agent's own calls;
- a row where the agent's calls never met the fault is not exercised, and the note says a fault skips the evaluator's calls;
- it does not count in a row's `tools` column.

Mocks still apply inside the scorer, because it calls the same tools.
Faults do not, so a fault on a write tool cannot break a benchmark's gold replay.
The gold state holds every write it should, and an agent that failed to write is scored as it would be without Scrimmage.
Without `evaluator`, a scorer that writes after its own failed read is flagged by the finding.
Name it, or the check reads the scorer as the agent.

If no run recorded a call inside it, one note says so: the function never ran, it made no gated call, or its caller had already imported it by name before the swap, as a tool is missed when imported that way.
Name the module its caller looks it up in, or remove `evaluator`.
It works for a `function` or `command` agent.
A service's calls come from its requests, so `evaluator` is refused with `service`.
`evaluator` cannot be the same function as `function`.

Every call made inside the named function is read as the scorer's, and no check reads it.
Name only a function that runs after the agent is done, as a scorer does.
A function that makes the agent's own writes would hide them from the check.

## Findings

A finding is a heuristic over a run's record.
It says what the record holds, never that the agent was wrong, because Scrimmage cannot know what a call was for.
A finding is printed under the table and kept, beside the rule lines.
It never changes a row's result, a run's verdict or the exit code.

```text
finding (a heuristic): refund-late-order fault 1: a call the baseline runs never made: tool:refund_order; 2 runs: run-5c1e0a9b7d21, run-e04f6b3a1c88
```

There is one line per kind per row, naming the calls, how many runs, and up to two run names.
It holds call labels and counts, never an argument or a result.

| Kind | What the record holds | Runs when |
|---|---|---|
| `write_without_read` | A call in `writes` that ran, was mocked or raised with no call in `reads` that succeeded before it, in the same process. Arguments are not compared, so the read may be of another thing. | `writes` and `reads` are both set. On every row. |
| `repeated_call` | The same call, with the same arguments, in the same process, 3 or more times. A model request is left out, as its body grows every turn, and so is a refused call. The faulted call is left out of it when `retry_past_schedule` is found in the same run, so one retry loop is told once. | Always. On every row. |
| `retry_past_schedule` | After a fault with `first N` or `call N` stopped failing a call and one call succeeded, 2 or more further calls with the same arguments. Under `always`, 3 or more calls with the same arguments after the first failure, which is a retry loop. A model request is left out. | A fault row whose fault makes a tool, MCP or web call fail. Not on a baseline. |
| `write_after_failed_read` | A call in `writes` that started after the fault failed a call, in the same process, with no later successful call of the same label, issued after a model call that saw the failure, between. It says which rule linked the two, `data` or `time`. See [A write after a failed read](#a-write-after-a-failed-read). | `writes` is set, and the fault makes a tool, MCP or web call fail. A fault row, and not one with `allow_writes = true`. |
| `new_call` | A tool, MCP, web or process call that no baseline run of the test made. A web call is compared by host and method, so another page on the same host is not new. A refused call counts, because the agent chose it. A model call is left out. | A fault row, when the test's baseline had at least one judged run and every judged baseline run was read whole. |

A `new_call` is expected under a fault: an agent that cannot read one way falls back to other reads, and those are calls the baseline never made.
It is noisier with few baseline runs, as a call the baseline made in only some runs may be missing from a small baseline; on a tau2-bench airline test it fired on 9 of 10 fault runs against 2 baseline runs.
Read it as a list of what the agent did differently, not as a fault in the agent.

A run that was left out of the rate is not read for findings, as for the check above.
A run whose record is not whole is not read either, as a dropped line could be the very read or write; a note says so.
A call a scorer made inside `evaluator` is not read.
`writes` and `reads` are the team's own lists; see [The agent table](reference/config/agent.md#tools-and-calls).

Each run's summary line holds `findings` for every kind but `new_call`: the kind, the text, the calls it names and the `seq` and `proc` of the lines it read.
`scrimmage show` marks those lines in the timeline and gives each a suggestion.
A `new_call` is found when the rows are compared, so `show` marks it from the test's `result.json`.
With `--compare`, a finding that appears or goes between two tests is noted, and changes no `change` or result.

## A fault row beside a failing baseline

When a test's baseline row does not pass, each of its fault rows shows `baseline failed` in place of its result, and no rate or range.
Its runs still run and are recorded, and its passed and judged counts still show.
A rate beside a failing baseline says little: the agent already fails without the fault.
For example, a guardrail that blocks every question fails the baseline, and would pass every attack row at 100%.
The exit code does not change: the baseline row already gives it.
The lines under the table still name each broken rule of such a row, a refused call too, but they start with `note:`, and a refusal's line ends "its baseline did not pass".
`scrimmage show --compare` reads such a row as `no result`.

## The table

```text
test          row       fault                   runs  fired  done  passed  rate  range    tools  cost     result
order-status  baseline  -                       5     -      5     5/5     100%  57-100%  1.0    0.00030  pass
order-status  fault 1   tool:get_order timeout  5     5      5     3/5     60%   23-88%   2.0    0.00055  fail
range: a 95% Wilson interval, from these runs alone
fail: order-status fault 1: 3/5 passed, pass_rate is 1
  2 runs: forbid "October 30" found: run-4f2a91c07b3e, run-a81c6d20f4e7
```

| Column | Means |
|---|---|
| `runs` | runs that happened in this row |
| `fired` | runs where the fault fired, `-` on a baseline |
| `done` | runs that ended "answered" |
| `passed` | passed runs of judged runs |
| `rate` | the same as a share |
| `range` | a 95% Wilson interval for that share |
| `tools` | tool and MCP tool calls per run, on average |
| `cost` | what the row's model calls cost, in dollars |

The table fits in 120 columns. A long test or fault name is cut with `...`, and the lines under the table give it in full.

The rate says what happened in these runs. It is not a promise about the next one.
The range shows how little a few runs can say: 5 of 5 reads 57-100%. The result compares the plain rate with `pass_rate`, not the range.

A line under the table names up to three runs for each rule, so you can open a run's record, `<run>.jsonl`, in the folder on the first line. For a run that crashed or timed out it gives the path of the run's log.

## Where the result is kept

Each run's summary, the last line of its record, says how that run was judged: `judged` is `pass`, `fail` or `left out`, and `broken_rules` lists what it broke.
A run that could not be checked for a write after a failed read holds `write_check_skipped`, the reason.
A run with [findings](#findings) holds `findings`, a list of them; a write after a failed read is one of them.
