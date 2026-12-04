# A Python function agent

A function agent is a Python function that takes the question and returns the answer.
Scrimmage imports it and calls it once per run, and changes nothing in your code.
[The function agent example](../examples/function-agent.md) is a complete project with its output.

## The file

Name the function under `[agent]` as `module:function`:

```toml
[agent]
function = "acme.agent:answer"
tools    = ["acme.tools:get_order", "acme.tools:check_inventory"]
real     = ["tool:check_inventory"]

[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]

[[test.mock]]
call    = "tool:get_order"
returns = "shipped, Oct 30"
```

`tools` lists the functions the agent calls as tools, and `real` lists the calls that may run for real.
[The agent table](../reference/config/agent.md) has every key.

## What Scrimmage does with it

Each run starts a new Python in the folder that holds `scrimmage.toml`.
That Python imports your module and calls the function with the test's `question` as one text.
If the function is async, Scrimmage waits for it.
A function that takes something else needs a small wrapper that builds its input, and the wrapper is the one named under `function`.
[A LangGraph agent](langgraph.md#the-graph-and-its-wrapper) shows one.

Scrimmage writes the answer to `SCRIMMAGE_ANSWER_FILE`, so what the function prints never mixes with it.
What it prints goes to `scrimmage-runs/<time>/<run>.out`.

## The answer

By default the function must return text.
A function that returns anything else, such as a dict or an object, needs `answer` under `[agent]`: the path to the answer inside what it returned.

```toml
[agent]
function = "package.graph:answer"
answer   = "messages[-1].text"
```

A path can use field names, dots and indexes.
It must lead to the answer, as text or a number.
A path to a list or a table is a test mistake, because tool results in it could pass a rule.
If the path does not fit, or the function returns something that is not text and `answer` is not set, the run ends as crashed.
Its `.log` file says which step failed.

## A framework

If your agent uses a framework Scrimmage has an adapter for, you write no `tools` list and change no code.
Scrimmage finds each tool when your code creates it.
This version has two adapters: LangChain tools, which [LangGraph](langgraph.md) runs, and the function tools of the [OpenAI Agents SDK](openai-agents.md).

The faults on model calls work under any framework, because they sit below it, in the HTTP library.
A tool on a framework with no adapter is not gated, so offering it to the model stops the test with a message naming it.
To gate such a tool, list its function under `tools`; see [the settings](../reference/config/agent.md#tools-and-calls).
The package may be installed editable, with `pip install -e` or `uv pip install -e`, under setuptools or hatchling.
Scrimmage finds the tool's module without importing it.

## Child processes and how a run stops

A function agent runs in a program Scrimmage starts.
So [child processes](child-processes.md#child-processes), [faults in children](child-processes.md#faults-in-children) and [how a run stops](child-processes.md#how-a-run-stops) work as they do for a script.
`scrimmage init --probe module:function` runs the function you name to draft a test; see [scrimmage init](../reference/cli/scrimmage-init.md).

## Limits

- [A function or a script agent](../limits/agents.md#a-function-or-a-script-agent) lists what Scrimmage does not see in such an agent.
- [Tools and frameworks](../limits/calls.md#tools-and-frameworks) lists the tools no gate can reach.
