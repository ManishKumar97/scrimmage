# The evaluator

The `[agent] evaluator` key names a scorer that runs in the agent's process, so that Scrimmage does not read the scorer's calls as the agent's.

Some agents score themselves.
A benchmark such as tau2-bench runs its evaluator in the agent's own process, after the conversation.
The evaluator replays the agent's writes and runs the expected actions, reads included, through the same tools.
Scrimmage gates all of those calls, so the [check for a write after a failed read](write-check.md) would read the scorer's write as the agent's.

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

If no run recorded a call inside it, one note says so: the function never ran, it made no gated call, or its caller had already imported it by name before the swap, as a tool is missed when imported that way.
Name the module its caller looks it up in, or remove `evaluator`.
It works for a `function` or `command` agent.
A service's calls come from its requests, so `evaluator` is refused with `service`.
`evaluator` cannot be the same function as `function`.

Name only a function that runs after the agent is done, as a scorer does.
A function that makes the agent's own writes would hide them from the check.
