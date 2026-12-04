# A Deep Agents agent

An agent made with LangChain's Deep Agents is a LangGraph graph, so it follows [A LangGraph agent](langgraph.md).
Its tools are LangChain tools, so the adapter gates them with no `tools` list.
Call it from a wrapper and read its answer from the state it returns:

```python
# package/deep.py
from deepagents import create_deep_agent


def answer(question: str) -> dict:
    return create_deep_agent(model="openai:gpt-5.5").invoke({"messages": [("user", question)]})
```

```toml
[agent]
function = "package.deep:answer"
answer   = "messages[-1].text"
real     = ["tool:ls", "tool:read_file", "tool:glob", "tool:grep", "tool:task"]
```

## The built-in tools

`create_deep_agent` always adds eight built-in tools: `ls`, `read_file`, `write_file`, `edit_file`, `delete`, `glob`, `grep` and `task`.
Scrimmage refuses each one the agent calls unless a mock names it or `real` lists it, so a test with no `real` line stops at the agent's first `ls` as a test mistake.
List `task` for a sub-agent to run at all.

On the default backend the files are held in the graph's state, in memory, so all eight work on nothing outside the run, and listing them is safe.
A backend that reaches anything outside the run, such as your disk, a store, a remote service or a shell, is not.
`write_file`, `edit_file` and `delete` then make lasting changes, and a shell backend adds an `execute` tool that runs commands.
Mock those, or leave them out of `real`.

A shell backend's `execute` runs `/bin/sh`, and a disk backend's `grep` runs `rg`.
Each start is also decided by the [process gate](../safety.md#child-processes), so a program stays refused until `real` lists `process:sh` or `process:rg`, even with the tool listed.

## Sub-agents

Its `task` tool runs a sub-agent in the same process.
The sub-agent's model calls share the test's budget and the call counters of each label, so `when = "call 2"` on `model` may land on the sub-agent's call.
The default general-purpose sub-agent uses the main agent's model, so give a sub-agent its own `model` in `subagents` to aim a fault at one of them.
Then name that model, as in [Failing one model](../faults/model-calls.md#failing-one-model): `call = "model"` with `model = "gpt-4.1"` counts only the calls to that model.
Two agents on the same model still share that count.

## The budget

On `claude-sonnet-4-6` a deep agent asks for 128000 output tokens on every call, so one call holds about $1.93 and a cap of $0.50 cannot start it.
Two settings fix that, and each takes one line under `[agent]`.

- `max_reply_tokens = 4096` lowers the request's output limit, so the cap stays hard and a longer reply is cut off.
- `hold_output_tokens = 16384` holds each call for less and sends the request as the agent wrote it, so the agent is tested as it ships and a reply longer than the hold can pass the cap.

Use the first when a cut-off reply is acceptable, and the second when it is not.
See [Holding less without changing the request](../budget.md#holding-less-without-changing-the-request).
[LangChain Deep Agents](../real-runs/deep-agents.md) records two runs against the default deep agent.
