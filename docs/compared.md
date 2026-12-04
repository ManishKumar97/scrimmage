# Compared with other tools

Fault injection is an established practice.
Chaos engineering fails servers and networks on purpose, to find weak points before an outage does.
Service proxies such as Envoy, which many companies run in front of their services, can add delays and errors to requests for the same reason.

## Prior work on AI agents

Others have applied the idea to AI agents.
These descriptions come from each project's own public pages, as of November 2026:

- [AgentChaos](https://arxiv.org/abs/2608.06790), a 2026 paper, injects server errors, truncated replies and corrupted content or tool-call fields into LLM API responses at run time, at the HTTP layer every agent shares, with no change to source code.
- [AgentCheck](https://arxiv.org/abs/2607.11098), a 2026 paper and workbench, injects faults at an MCP server, records and replays tool calls, and scores runs with rules and a model judge.
- [ReliabilityBench](https://arxiv.org/abs/2601.06112), a 2026 benchmark, measures agents under timeouts, rate limits, partial replies and schema changes.
- [Owotogbe and others](https://arxiv.org/abs/2505.03096), a 2025 paper, propose chaos engineering for systems of several LLM agents.
- [agentbreak](https://github.com/mnvsk97/agentbreak) is a proxy that the agent's base URL points at; it injects latency, HTTP errors and broken replies into OpenAI, Anthropic and MCP calls.
- [aimock](https://github.com/CopilotKit/aimock), from CopilotKit, is a mock server for model APIs, MCP tools and more, also reached by changing the base URL.

## What Scrimmage reproduces and what it adds

Scrimmage reproduces this practice for a Python agent's own calls.
It is a reproduction and an extension of the work above, not a new kind of tool.
What it adds is in how it applies the practice:

- It gates the agent's own Python tools by import path, inside the process, with no proxy.
- It refuses a gated tool call, a gated MCP tool call or a gated web write through httpx, httpx2, requests, urllib3, urllib.request, http.client or aiohttp unless the test lists it.
  What is not gated is on [Limits](limits/calls.md).
- It judges each answer with rules you write, over repeated runs.
