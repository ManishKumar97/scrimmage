# Benchmarks

These are real measurements, all from one machine.
Treat them as a guide to the size of each cost, not as a promise about yours.

**Machine:** a Microsoft Azure `Standard_D4as_v4` virtual machine, x86_64, with 4 vCPUs and Linux, running Python 3.11.17.

**Where the numbers come from:**

- Every number on this page comes from one run of `tests/benchmark.py` with the default 5 rounds.
- Commit: `c18d90b`.
- Date: 2026-12-01, 22:05 UTC.
- The run had the machine to itself, with no other work running.
- The load average was 0.21 when the run was staged and 0.21 at its start.
- It read 1.36 at the end of the run.
- Libraries, as installed by `uv sync` at that commit: httpx 0.28.1, httpx2 2.16.0, openai 3.46.0, anthropic 2.12.0, mcp 2.3.0, uvicorn 0.54.0 and langchain-core 1.8.4.

**To reproduce them,** from the root of a clone, after `uv sync`:

```sh
uv run python tests/benchmark.py
```

The command prints every table below.
`--rounds N` sets the repeats (5 by default); `--section calls` runs one measure at a time.
Run it on an otherwise idle machine.

A local server in its own process takes the place of the network, so network time is not in any number.
Gated calls go through the real gates, a real control server and the real sender thread.
Each measure was repeated 5 times; the range after each figure is the spread between those repeats.
The first calls of each kind, which set up connections, are left out.
The web reply is about 1 KB, the OpenAI model reply is 796 bytes, and the Anthropic model reply is 576 bytes.

## Time added per gated call

Each row is the same call made with Scrimmage and without it, one after the other.
The table gives the time added at the median and at the 99th percentile, in microseconds.

| Call | Ungated p50 | Gated p50 | Added p50 (spread) | Ungated p99 | Gated p99 | Added p99 (spread) |
|---|---|---|---|---|---|---|
| Tool call, sync | 0.2 | 54.2 | 54.0 (53.7 to 54.8) | 0.3 | 108.8 | 108.5 (100.2 to 116.8) |
| Tool call, async | 0.3 | 55.4 | 55.1 (54.1 to 55.5) | 0.3 | 114.7 | 114.4 (99.8 to 121.1) |
| Tool call, args miss, on a tool under `real` | 0.2 | 148.8 | 148.6 (147.5 to 149.9) | 0.3 | 324.4 | 324.1 (299.6 to 336.6) |
| Web request through httpx, sync | 386.9 | 739.1 | 358.2 (328.3 to 381.6) | 564.6 | 1211.0 | 675.9 (490.1 to 1049.4) |
| Web request through httpx, async | 644.3 | 1112.2 | 463.6 (402.4 to 488.7) | 842.9 | 1569.2 | 698.5 (595.3 to 726.3) |
| Model call, sync, budget on | 1230.1 | 2880.7 | 1650.6 (1638.4 to 1717.3) | 1386.9 | 4178.2 | 2791.2 (2673.6 to 3408.7) |
| Model call, async, budget on | 1559.3 | 3707.6 | 2132.0 (2032.9 to 2153.7) | 1748.5 | 5194.8 | 3352.6 (3332.7 to 3794.5) |
| Model call, sync, budget off | 1230.1 | 1887.0 | 658.9 (631.9 to 686.3) | 1386.9 | 2487.1 | 1051.2 (785.5 to 1302.0) |
| Model call, async, budget off | 1559.3 | 2300.6 | 752.5 (665.4 to 772.6) | 1748.5 | 3062.2 | 1418.0 (868.9 to 2906.7) |
| MCP tool call, stdio, async | 1263.5 | 1557.6 | 290.7 (266.2 to 313.8) | 1444.2 | 2243.8 | 805.3 (366.9 to 979.3) |
| Anthropic model call, sync, budget on | 1025.6 | 2635.9 | 1598.8 (1572.7 to 1636.4) | 1129.3 | 3980.5 | 2888.5 (2747.4 to 3295.1) |
| Anthropic model call, sync, budget off | 1025.6 | 1623.9 | 601.9 (569.4 to 641.1) | 1129.3 | 2131.3 | 1002.9 (967.6 to 1817.3) |
| Anthropic model call, async, budget on | 1325.2 | 3227.8 | 1893.6 (1864.9 to 2155.0) | 1419.2 | 4644.3 | 3273.3 (3030.1 to 3499.7) |
| Anthropic model call, async, budget off | 1325.2 | 1997.8 | 672.7 (647.9 to 757.0) | 1419.2 | 2552.2 | 1164.2 (1101.9 to 1424.6) |

A mocked call makes no real call, so it has no ungated row to compare with.
A mocked tool call takes 53.1 µs at the median, and a mocked web request 210.5 µs.
A call that misses a mock with `args`, on a tool under `real` by name, runs for real and adds about 149 µs, as it looks for the nearest mock and keeps the evidence.

A gated model call with a budget on makes one extra signed request to the runner, to hold the call's money.
That is the largest part of the time it adds.

A real provider's response time was not measured here.
If a model call takes 200 ms, the 1.7 ms a sync call adds with a budget on is 0.8 percent, and the 2.1 ms an async call adds is 1.1 percent.
The Anthropic rows are close: 1.6 ms sync and 1.9 ms async with a budget on.

The MCP library has no sync client, so MCP has only an async row.
The MCP rows use the stdio transport.

## Change since the last page

The last page came from a run of 2026-11-20 at `2b011b8`.
Most rows moved by less than 10 percent.
These moved more:

- A model call with the budget off added 485.2 µs sync and 611.8 µs async then.
  It adds 658.9 and 752.5 now (+36% and +23%), outside both spreads.
  A bisect with 3 rounds of the calls measure found the rise in steps, not at one commit.
  A run at `2b011b8` gave 473.3 sync and 566.0 async.
  A run at `1ce56e8` on 21 November gave 500.2 and 613.9, and one at `adc4b3a` on 22 November gave 535.1 and 637.3.
  A run at `22ad91a` on 23 November gave 568.1 and 628.5.
  A run at `2d0821c`, the 25 November merge of the Anthropic work, gave 638.9 and 744.0.
  A run at `f519a0e` on 27 November gave 626.0 and 734.4.
  The largest single step is between `22ad91a` and `2d0821c`, which holds the Anthropic provider and PR #191 (unknown tool for both providers).
  Since PR #191, every chat model call also computes a key from the conversation's system messages and first user message, and remembers the tool names the request offers, so that an `unknown tool` fault can name a tool the model was offered before and is not offered now.
  The key alone takes about 30 µs on a small request, measured by itself.
  The rest of the added time between those two commits is not traced to one change.
- `scrimmage check` on the example adds 86.3 ms now, against 65.0 ms (+33%).
  It is not explained.
- The MCP call adds 290.7 µs now, against 341.0 µs (-15%).
  Its spread in this run, 266.2 to 313.8, is wide.

These rows moved by less, and are not explained:

- A tool call adds 54.0 µs sync and 55.1 µs async, against 52.1 and 51.9.
- A mocked tool call takes 53.1 µs, against 50.4.
- The async web request adds 463.6 µs, against 444.4.
- The first line of a root process comes at 92.3 ms added, against 86.2, and the import of `scrimmage.cli` at 63.2 ms, against 61.0.

The model calls with a budget on moved down: 1650.6 µs sync, against 1733.6, and 2132.0 async, against 2214.0.

## Not measured

- Injected fault paths.
- Streamed responses, on web requests or model calls.
- MCP over HTTP.
- Bodies that contain secrets.
- A real provider's latency.

## Agent startup

The time from just before the process starts to its first line of code, and to its exit, for a program that does nothing.
Each column is in milliseconds, against plain Python.

| Process | First line (spread) | Added | Exit (spread) | Added |
|---|---|---|---|---|
| Plain Python | 9.2 (9.1 to 9.3) | 0 | 11.1 (11.0 to 11.3) | 0 |
| Hooks loaded, root process | 101.5 (101.3 to 101.9) | 92.3 | 120.8 (118.6 to 121.7) | 109.6 |
| Hooks loaded, child process | 94.3 (94.1 to 94.9) | 85.2 | 109.6 (109.6 to 111.8) | 98.6 |
| Through `scrimmage-run`, the real path | 123.9 (123.4 to 125.8) | 114.6 | 144.1 (142.3 to 144.3) | 132.9 |

A run's root process wakes the thread that sends records when it exits, so its last records go at once and it does not wait for that thread's 100 ms window.
A child process sends each record as it is made, so it has none left to send.

## CLI

Wall time in milliseconds, with the median of 5 repeats of 5 commands each.

| Command | Wall ms (spread) | Added to plain Python |
|---|---|---|
| Plain Python | 11.2 (11.0 to 11.3) | 0 |
| Import of `scrimmage.cli` | 74.3 (73.8 to 74.5) | 63.2 |
| `scrimmage --help` | 79.4 (79.2 to 79.7) | 68.2 |
| `scrimmage check` on the example | 97.6 (97.1 to 97.9) | 86.3 |

## Runner overhead per run

For an agent that does nothing, started one at a time, in milliseconds.
The cost per run comes from the slope between a test of 1 run and a test of 11 runs.

| Measure | ms (spread) |
|---|---|
| Whole cost of one run | 166.7 (166.2 to 166.8) |
| The same agent under plain Python | 11.8 (11.8 to 12.0) |
| Added per run by the runner and hooks | 154.7 (154.2 to 155.0) |
| Fixed cost of one `scrimmage test` | 600.5 (599.1 to 605.4) |

## Budgets

The suite's slow tier has a test, `tests/test_benchmark_budgets.py`, that fails when a cost goes over its ceiling.
The ceilings are set far above today's quiet numbers, and above the worst seen on a machine under heavy load.
That is 9.1 to 9.3 times for a tool call, 16.8 times for a sync web request, 16.2 times for an async one, 20.6 times for an MCP call, 12.1 times for a sync model call, 10.8 times for an async one, and 6.0 to 8.8 times for the CLI.
So they do not fail because the machine is busy, and they catch only a large slowdown.
Of the per-call ceilings, only the tool call's catches one added round trip to the runner.
A sync web request needs about 5.6 ms added to fail, and an async one about 7.0 ms.
A sync model call needs about 18.3 ms added to fail, and an async one about 20.9 ms.
The wait at exit is not caught by a ceiling.
A test that sets the sender's window to an hour catches it, with no clock.

The same test file has two checks that use no clock.
One counts the requests to the runner that a gated call waits on, as they go on the wire: none for a tool, a web request or an MCP call, one for a model call with a budget, and none for a model call without one.
That holds for a program's root process, whose record lines go through a sender thread.
A child process sends each line as it is made, and the call waits on that request.
The count leaves the sender thread out, and the child case is not measured here.
The other two import `scrimmage.cli` and `scrimmage.bootstrap` in new processes.
The first checks that the runner, `openai`, `httpx`, `importlib.metadata` and the modules the runner brings are not loaded.
The second checks that the SDK has not loaded `asyncio`, `importlib.metadata`, `concurrent.futures`, `logging`, `openai` or `httpx`.

Nothing enforces a smaller slowdown.

| Measure | Ceiling |
|---|---|
| Tool call, added | 500 µs |
| Tool call that misses a mock, added | 1.5 ms |
| Web request, added | 6 ms sync, 7.5 ms async |
| Model call with a budget, added | 20 ms sync, 23 ms async, for OpenAI and Anthropic calls alike |
| MCP tool call, added | 6 ms |
| Startup, added to the first line | 800 ms |
| Startup, added to process exit | 1150 ms |
| `scrimmage check`, added | 520 ms |
| `scrimmage --help`, added | 600 ms |
| Import of `scrimmage.cli`, added | 500 ms |
| One run, added | 1450 ms |

## What the test suite already shows

These are not timings.
Each one is a check, in the repository's test suite, that an injected failure reaches the agent the same way a real one does.
Each runs on a fake model server, with no API key.
Run each command from the root of a clone, after `uv sync`.

| Check | What it shows | Command |
|---|---|---|
| A real tool timeout against an injected one | A `get_order` that really times out against a system that never answers, and one with a `timeout` fault, raise the same error type into the agent's loop, and the loop tells the model the same thing | `uv run pytest -n0 tests/test_real_against_injected.py` |
| A real HTTP 429 against an injected one | A 429 from the model server and a `status 429` fault end the same way in the agent, on a plain call and on a streamed one | `uv run pytest -n0 "tests/test_model_faults.py::test_a_real_429_and_the_injected_one_end_the_same_way"` |
| A real LangChain tool error against an injected one | A tool that really raises `ToolException`, and an `error` fault, give the same outcome, with and without error handling in the graph | `uv run pytest -n0 "tests/test_langgraph.py::test_a_real_toolexception_and_an_injected_error_are_handled_alike"` |
| The fake model's replies against real ones | Every field the fake model server sends is in a reply saved from a real call to OpenAI | `uv run pytest -n0 tests/test_fixtures_match_real.py` |
| The pages of this site | Every example and the quickstart run, and print what their pages show | `uv run pytest -n0 tests/test_docs_examples.py` |

The suite also requires at least 95% branch coverage of the product code, measured in every process a test starts, across Python 3.12 to 3.14.
Python 3.11 runs every test with no coverage tracer, as its `sys.settrace` can fail in a new thread while another thread is in an audit hook.
