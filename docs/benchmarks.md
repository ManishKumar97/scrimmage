# Benchmarks

These are real measurements, all from one machine.
Treat them as a guide to the size of each cost, not as a promise about yours.

**Machine:** a Microsoft Azure `Standard_D4as_v4` virtual machine, x86_64, with 4 vCPUs and Linux, running Python 3.11.17.

**Where the numbers come from:**

- Every number on this page comes from one run of `tests/benchmark.py` with the default 5 rounds.
- Commit: `5b2f60c`, a clean tree after `uv sync`.
- Date: 2026-12-02, staged at 08:38 UTC and finished at about 08:43 UTC.
- The load average was 0.10 when the run was staged (0.47 over five minutes).
- It read 0.97 at the end of the run.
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
| Tool call, sync | 0.2 | 54.2 | 54.0 (53.5 to 55.3) | 0.3 | 114.7 | 114.4 (103.5 to 118.2) |
| Tool call, async | 0.3 | 55.3 | 55.0 (53.6 to 55.9) | 0.3 | 110.3 | 110.0 (101.6 to 119.5) |
| Tool call, args miss, on a tool under `real` | 0.2 | 150.7 | 150.5 (149.1 to 153.5) | 0.3 | 347.2 | 346.9 (332.8 to 376.9) |
| Web request through httpx, sync | 391.6 | 756.5 | 363.8 (352.8 to 402.8) | 560.1 | 1244.7 | 684.2 (663.7 to 696.8) |
| Web request through httpx, async | 655.6 | 1137.3 | 488.2 (441.3 to 489.1) | 879.5 | 1691.3 | 817.8 (731.2 to 898.5) |
| Model call, sync, budget on | 1247.1 | 3151.7 | 1904.6 (1713.5 to 2034.1) | 1382.2 | 4687.9 | 3300.4 (2955.7 to 3511.5) |
| Model call, async, budget on | 1588.0 | 4165.0 | 2569.4 (2185.7 to 2721.2) | 1721.5 | 5631.1 | 3949.6 (3288.2 to 4353.1) |
| Model call, sync, budget off | 1247.1 | 1984.5 | 737.4 (669.8 to 790.2) | 1382.2 | 2726.8 | 1286.3 (1048.1 to 1754.6) |
| Model call, async, budget off | 1588.0 | 2512.6 | 927.6 (751.1 to 975.9) | 1721.5 | 3306.6 | 1609.2 (1171.3 to 1756.8) |
| MCP tool call, stdio, async | 1311.5 | 1625.3 | 308.2 (273.3 to 327.3) | 1431.0 | 2301.3 | 893.7 (797.8 to 966.0) |
| Anthropic model call, sync, budget on | 993.0 | 2897.5 | 1911.1 (1782.1 to 2193.6) | 1140.3 | 4336.5 | 3196.2 (3012.3 to 3667.5) |
| Anthropic model call, sync, budget off | 993.0 | 1705.9 | 676.2 (662.0 to 733.1) | 1140.3 | 2295.3 | 1149.7 (1009.4 to 1276.5) |
| Anthropic model call, async, budget on | 1266.8 | 3721.0 | 2429.3 (2097.9 to 2751.0) | 1395.2 | 5448.3 | 4095.5 (3117.0 to 4775.6) |
| Anthropic model call, async, budget off | 1266.8 | 2117.3 | 825.6 (745.3 to 909.1) | 1395.2 | 2768.3 | 1324.5 (1105.9 to 1666.3) |

A mocked call makes no real call, so it has no ungated row to compare with.
A mocked tool call takes 54.0 µs at the median, and a mocked web request 209.6 µs.
A call that misses a mock with `args`, on a tool under `real` by name, runs for real and adds about 151 µs, as it looks for the nearest mock and keeps the evidence.

A gated model call with a budget on makes one extra signed request to the runner, to hold the call's money.
That is the largest part of the time it adds.

A real provider's response time was not measured here.
If a model call takes 200 ms, the 1.9 ms a sync call adds with a budget on is 1.0 percent, and the 2.6 ms an async call adds is 1.3 percent.
The Anthropic rows are close: 1.9 ms sync and 2.4 ms async with a budget on.

The MCP library has no sync client, so MCP has only an async row.
The MCP rows use the stdio transport.

## Change since the last page

The last page came from a run of 2026-12-01 at `c18d90b`.
The model-call rows are higher in this run:

| Row | Last page, µs | This run, µs |
|---|---|---|
| Model call, sync, budget on | 1650.6 | 1904.6 |
| Model call, async, budget on | 2132.0 | 2569.4 |
| Model call, sync, budget off | 658.9 | 737.4 |
| Model call, async, budget off | 752.5 | 927.6 |
| Anthropic model call, sync, budget on | 1598.8 | 1911.1 |
| Anthropic model call, async, budget on | 1893.6 | 2429.3 |
| Anthropic model call, sync, budget off | 601.9 | 676.2 |
| Anthropic model call, async, budget off | 672.7 | 825.6 |

Only part of this rise is traced to a code change.
On 2026-12-02 an interleaved A/B ran the calls section, 3 rounds, alternating the commit before the registry check (`49964848`) and this commit (`5b2f60ca`), twice each, at a load of 1.0 to 1.4.
It gave the same figures within the spread for the model call with a budget on, sync and async.
The sync call with the budget off was about 40 µs higher after the commit, within the spread: 610.7 and 694.7 µs before, 713.6 and 678.5 µs after.
The async call with the budget off was about 70 µs higher after the commit: 762.6 and 739.4 µs before, 831.7 and 816.8 µs after.
Both builds in the A/B gave figures close to the last page, below this run's, though the A/B ran at a higher load.
So the A/B does not reproduce the rest of the rise in this run, and the rest is not explained.

The other rows moved by less than 10 percent, and are not explained:

- A tool call adds 54.0 µs sync and 55.0 µs async, against 54.0 and 55.1.
- The web request adds 363.8 µs sync and 488.2 µs async, against 358.2 and 463.6.
- The MCP call adds 308.2 µs, against 290.7.
- The first line of a root process comes at 95.0 ms added, against 92.3, and `scrimmage check` adds 92.0 ms, against 86.3.

The page before that came from a run of 2026-11-20 at `2b011b8`.
A model call with the budget off added 485.2 µs sync and 611.8 µs async then.
The 2026-12-01 page had 658.9 and 752.5 (+36% and +23%), outside both spreads.
A bisect with 3 rounds of the calls measure found that rise in steps, not at one commit.
A run at `2b011b8` gave 473.3 sync and 566.0 async.
A run at `1ce56e8` on 21 November gave 500.2 and 613.9, and one at `adc4b3a` on 22 November gave 535.1 and 637.3.
A run at `22ad91a` on 23 November gave 568.1 and 628.5.
A run at `2d0821c`, the 25 November merge of the Anthropic work, gave 638.9 and 744.0.
A run at `f519a0e` on 27 November gave 626.0 and 734.4.
The largest single step is between `22ad91a` and `2d0821c`, which holds the Anthropic provider and PR #191 (unknown tool for both providers).
Since PR #191, every chat model call also computes a key from the conversation's system messages and first user message, and remembers the tool names the request offers, so that an `unknown tool` fault can name a tool the model was offered before and is not offered now.
The key alone takes about 30 µs on a small request, measured by itself.
The rest of the added time between those two commits is not traced to one change.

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
| Plain Python | 9.5 (9.4 to 9.7) | 0 | 11.5 (11.1 to 12.0) | 0 |
| Hooks loaded, root process | 104.6 (104.4 to 107.6) | 95.0 | 126.0 (125.3 to 127.6) | 114.6 |
| Hooks loaded, child process | 97.3 (96.8 to 97.6) | 87.8 | 115.5 (114.6 to 118.2) | 104.0 |
| Through `scrimmage-run`, the real path | 128.2 (126.6 to 128.6) | 118.6 | 149.2 (148.4 to 149.4) | 137.3 |

A run's root process wakes the thread that sends records when it exits, so its last records go at once and it does not wait for that thread's 100 ms window.
A child process sends each record as it is made, so it has none left to send.

## CLI

Wall time in milliseconds, with the median of 5 repeats of 5 commands each.

| Command | Wall ms (spread) | Added to plain Python |
|---|---|---|
| Plain Python | 11.5 (11.4 to 11.6) | 0 |
| Import of `scrimmage.cli` | 76.3 (76.0 to 78.1) | 65.0 |
| `scrimmage --help` | 82.4 (81.6 to 84.2) | 70.9 |
| `scrimmage check` on the example | 103.4 (100.6 to 104.6) | 92.0 |

## Runner overhead per run

For an agent that does nothing, started one at a time, in milliseconds.
The cost per run comes from the slope between a test of 1 run and a test of 11 runs.

| Measure | ms (spread) |
|---|---|
| Whole cost of one run | 167.4 (166.9 to 167.9) |
| The same agent under plain Python | 12.0 (12.0 to 12.3) |
| Added per run by the runner and hooks | 155.3 (154.5 to 155.9) |
| Fixed cost of one `scrimmage test` | 607.7 (605.9 to 612.4) |

## Budgets

The suite's slow tier has a test, `tests/test_benchmark_budgets.py`, that fails when a cost goes over its ceiling.
The ceilings are set far above today's quiet numbers, and above the worst seen on a machine under heavy load.
That is 9.1 to 9.3 times for a tool call, 16.5 times for a sync web request, 15.4 times for an async one, 19.5 times for an MCP call, 10.5 times for a sync model call, 9.0 times for an async one, and 5.7 to 8.5 times for the CLI.
So they do not fail because the machine is busy, and they catch only a large slowdown.
Of the per-call ceilings, only the tool call's catches one added round trip to the runner.
A sync web request needs about 5.6 ms added to fail, and an async one about 7.0 ms.
A sync model call needs about 18.1 ms added to fail, and an async one about 20.4 ms.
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

The suite also requires at least 95% coverage of the product code, lines and branches counted together, measured in every process a test starts, across Python 3.12 to 3.14.
At 5bc2ce0 (CI run 46863066130, 2 December 2026), lines and branches together were 95.13%, and branches alone 92.56%.
Python 3.11 runs every test with no coverage tracer, as its `sys.settrace` can fail in a new thread while another thread is in an audit hook.
