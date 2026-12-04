# Examples

Each example is a small, complete project: the agent's code, its `scrimmage.toml`, and what `scrimmage test` prints.
Find the one that matches your agent's shape and what you want to see fail.
Most start from the [function agent](function-agent.md) and change one thing.

## A tool fails

| Agent shape | What fails | Example |
|---|---|---|
| A function with its own loop | A tool raises an error | [A function agent](function-agent.md) |
| A script that starts a child process | A write in the child is refused, then mocked | [A script agent](script-agent.md) |
| A graph on LangGraph | A tool error crashes the graph | [A LangGraph agent](langgraph.md) |
| An agent on the OpenAI Agents SDK | A tool raises, and the SDK tells the model | [An OpenAI Agents SDK agent](openai-agents.md) |
| A function agent behind FastAPI | A tool fails inside a running service | [A FastAPI service agent](service-agent.md) |

## A call to another system fails

| Agent shape | What fails | Example |
|---|---|---|
| A tool that makes a web request | The service returns a 503 | [A tool that makes a web request](web-request.md) |
| A tool that calls a service | The service is gone, and recorded replies take its place | [A tool that calls a service](recording.md) |
| An agent that uses MCP tools | An MCP tool times out or errors | [An MCP agent: a tool that times out](mcp.md) |
| An agent that uses MCP tools | The server drops a tool the model was offered | [An MCP agent: a tool that disappears](unknown-tool.md) |
| A function agent | A tool result names a tool the agent does not have | [A tool result that names a tool](unknown-tool-result.md) |

## The model fails

| Agent shape | What fails | Example |
|---|---|---|
| An agent on the anthropic library | The model is overloaded, `status 529` | [An anthropic-library agent](anthropic-agent.md) |
| An agent with a fallback model | One model returns 429 and the fallback answers | [A fallback model](one-model.md) |
| An agent behind a model gateway | A gateway alias returns 429, and the reply states its cost | [An agent behind a model gateway](gateway.md) |

## The test itself

| Agent shape | What you see | Example |
|---|---|---|
| A function agent | A rule that is too narrow fails a right answer, then the fix | [A rule that is too narrow](judging.md) |
| A looping agent | A budget that runs out, and a model with no price that is refused | [A looping agent](budget.md) |
| A repository | A failed row fails the GitHub Actions job | [A repository in CI](ci.md) |

## How these pages are checked

Every file and every output on these pages is taken from a run.
The repository's test suite reads each page, writes its files into a new folder, runs `scrimmage test`, and compares what it prints with the page, line by line.
Only the folder name and the run ids are allowed to differ.
That suite uses a fake model server with scripted replies, so it needs no API key.

With your own key, the answers will use different words, and the costs will differ a little.
