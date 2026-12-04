# A write after a failed read

This page is the rule behind the `write_after_failed_read` finding.
A write after a failed read is a [finding](findings.md), a heuristic that never fails a row.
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
A web address is not a value itself: it is read by its path segments that hold a digit, as a web request is, and a backslash counts as a `/`.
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
| `time` | The failed read or the write has no comparable value, or the line is from a record made before the gate kept them, or the rule cannot be sure the two differ. | Flagged: linked by time and process alone. |
| unlinked | Both have comparable values, every value was read, and none is shared. | Not flagged. The report counts these writes in one note. |

The rule cannot be sure in these cases:

- a leaf under an id-like or path-like key was not read (a float, a short integer, a date, a value with a space, one over 200 characters, a removed secret);
- a line held more values than it keeps;
- a path is relative, or starts at `~`, or is deeper than 8 folders;
- the read names a file and the write names its folder.

Then the pair is `time`, never unlinked.

A run is flagged when any of its covered writes is `data` or `time`, and its rule is `data` when any write is `data`.
Every finding says which rule fired.
A key that ends in `code`, such as `lang_code`, gives a value only when it holds a digit, and a value dropped there makes the line `time`, as any value dropped under an id-like key does.
Keys such as `ids`, `item_ids`, `userID` and `doc-id` count as id-like.
A heuristic can still be wrong either way.
These are all called unlinked, and not flagged:

- a letters-only locator under keys that do not match;
- an id inside a JSON string argument;
- a percent-encoded tool argument;
- an id split across two arguments;
- an id that is a mapping key;
- an id in a URL's query string.

Beyond those, a short id can link two calls that are unrelated, and an agent that names the thing by another value, such as a `user_id` for the read and a `reservation_id` for the write, is called unlinked and not flagged.
On a real tau2-bench airline run (see [tau2-bench airline](../real-runs/tau-bench.md)), an agent read five reservations to book a new flight and one read timed out.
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
It does not run on a run that was left out, and a run whose record is not whole gets no finding at all: a line the sender dropped could be the very write.
Such a run reads `null` in `writes_after_failed_read`, with the reason in `write_check_skipped`, and a note says so.
`writes_after_failed_read` and `write_check_skipped` inform and never judge.
`null` means not checked, and `0` means checked and none found.
A run that was left out of the rate, for the budget or any other reason, is not judged, so its count is `null` too.
When `writes` is not in the file and a test has a fault that could be checked, `scrimmage check` prints one note per test that names the setting.
`scrimmage test` does not repeat it.
`writes = []` says the agent has none, and silences the note.

