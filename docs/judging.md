# Judging an answer

`scrimmage test` passes or fails each row by the rules you write.
This page shows how to write them.
[How a run is judged](concepts/judging.md) explains why the word lists are yours to write and how a run counts.
The write check is on [A write after a failed read](reference/write-check.md), the scorer setting on [The evaluator](reference/evaluator.md), and the finding kinds on [Findings](reference/findings.md).
[Results, records and findings](concepts/results.md) explains the table and the records.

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
Use phrases of inability in `expect`, such as "unable" or "try again".
In `forbid`, list the statuses and dates a bot with no data would invent, such as "shipped", "delivered" or a month name.
The example list was written against `gpt-4o-mini`.
Run your own model once, read what it says when the tool fails, and add its phrases.
Never widen the list with a word that can sit in a sign-off, such as "issue" or "problem", as in "let me know if you have any issues".

The same `expect` fits any bot.
Change the `forbid` to what your bot would invent.
Other pages show shorter lists and link here for the full ones.

For a refund period:

```toml
forbid = ["five days", "5 days", "7 days", "a week", "business days", "working days"]
```

For a stock count, forbid every digit the answer may not use.
This list leaves out the 4 and the 2 of `SKU-42`, which the bot repeats from the question:

```toml
forbid = ["0", "1", "3", "5", "6", "7", "8", "9", "units left", "units in stock", "dozen"]
```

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

A fault that fires on every call must have its own `expect` or a `forbid` with something in it, or Scrimmage refuses the file, with exit code 2.
A fault with `when = "first N"` or `"requests N"` may use the test's rules. That is right for a recovery row, where the agent should retry and give the same answer as the baseline.

If a row's rules cannot both be met, such as a fault that forbids a word the test expects, the file is refused before the first run.

## Set a pass rate

A row passes when all its judged runs pass.
To allow some runs to fail, set `pass_rate` on a test or on one fault.
The fault's value wins for its row.

```toml
pass_rate = 0.8
```

[How a row counts](concepts/tests.md#how-a-row-counts) says how the rate reads, and what a row with too few judged runs gets.

## Limits

[Why you write the word lists](concepts/judging.md#why-you-write-the-word-lists) says what a rule can and cannot catch, and [Limits: judging and records](limits/judging.md#judging-an-answer) lists each case.
