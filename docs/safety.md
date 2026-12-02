# Safety

A test runs your agent many times.
A tool that changes data, such as `refund_order`, must never run for real by accident.
Scrimmage stops that for [gated](concepts.md#gate) calls.
The calls it does not gate are on [Limits](limits/calls.md).

Nothing can reliably tell a read from a write by looking at a tool, so Scrimmage does not try.

This page has the rules each gate applies, call by call.
Where your data goes, the control channel, records and how to report a problem are on [Security](security.md).

## A gated tool is refused unless the test allows it

A gated tool call, MCP tool call or web write other than a `GET` or `HEAD` runs for real only if the test lists it under `real`; a call the test mocks does not run at all.

*Checked by: `tests/test_decide.py::test_a_mock_wins_over_real`, `tests/test_decide.py::test_a_listed_tool_runs_for_real`, `tests/test_decide.py::test_an_unlisted_unmocked_tool_is_refused`, `tests/test_langgraph.py::test_an_unlisted_write_tool_is_refused_and_never_runs`, `tests/test_mcp.py::test_an_unlisted_tool_is_refused_and_never_reaches_the_server`, `tests/test_web_requests.py::test_every_method_but_get_and_head_is_refused`, `tests/test_tool_gate.py::test_a_mocked_tools_body_never_runs`, `tests/test_mcp.py::test_the_server_never_sees_a_mocked_or_faulted_call`, `tests/test_web_requests.py::test_a_mocked_write_is_answered_and_never_sent`, `tests/test_http_gate.py::test_a_mocked_web_request_is_answered_by_the_mock_and_never_sent`*

In a service, a write made outside any request runs only if `background_real` lists it.

*Checked by: `tests/test_threadctx.py::test_an_outside_write_listed_under_background_real_passes_and_one_under_real_alone_does_not`, `tests/test_threadctx.py::test_background_real_lets_an_outside_call_through_and_never_a_call_inside_a_run`*

A [gated](concepts.md#gate) tool call runs for real only if it is listed under `[agent] real`, in your program or in a child process that joined the run.
Any tool can be mocked instead, write tools included, so a test can give `refund_order` a fixed reply and see what the agent does next.

| Tool call, not mocked | Listed under `real` | What happens |
|---|---|---|
| `tool:check_inventory` | yes | Runs for real |
| `tool:refund_order` | no | Refused; the run stops as "refused call" |

A refused call raises `ScrimmageRefused`, an error of Scrimmage's own.
Its message names the call and the two fixes: mock it, or add it to `real` if it is safe.

Your code, or a framework, might swallow that error and carry on, and the next tool could be another write.
So one refusal ends the run: Scrimmage fails every gated call after it, and the runner stops the program.

If you have decided every tool is safe, write `real = ["tool:*"]`; the run table then says so in its header.
This does not cover a call that misses a mock with `args`: such a gated call is refused unless its label is under `real` by name, because `tool:*` includes tools that write.
A mock with no `args` on a tool that writes answers every call and hides any difference between calls; `args` pins it to the arguments you name.

## A tool the gate cannot reach

A listed tool your code also keeps in a module-level dict, list, tuple or set, or one level inside one, stops the test before the agent runs.
One kept on an object or wrapped, such as in a `functools.partial` or a tool object, stops the whole test when the model asked for it and the call did not reach the gate.
By then it has run for real once in each run that reached it: once with `parallel = 1`, in at most N runs with `parallel = N` (4 by default for a function or script agent), and once for each call when a reply calls it several times.

*Checked by: `tests/test_held_tools.py::test_a_tool_a_container_still_holds_stops_the_test_before_it_runs`, `tests/test_held_tools.py::test_each_plain_container_that_holds_the_function_stops_the_import`, `tests/test_held_tools.py::test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test`, `tests/test_held_tools.py::test_a_skipped_gate_stops_the_whole_test_so_the_tool_runs_at_most_once_per_started_run`, `tests/test_held_tools.py::test_a_reply_that_asks_twice_needs_two_calls_at_the_gate`*

A tool under `tools` is gated by replacing its module attribute once its module has run.
Code that kept the real function somewhere else while that module loaded, such as in a registry, a list of tools, an object or a `functools.partial`, can call it past the gate.
Two checks stop such a test as a mistake.

1. As the module loads, Scrimmage reads the containers your own modules hold at module level: a dict, list, tuple, set or frozenset, as a global or one level down.
   One that holds the function stops the test before the agent runs and before any call, and names the place, such as `acme.registry.REGISTRY['refund_order']`.
2. In a run, when a real model reply asks for a listed tool, and a later model request carries that call back with its answer while no call to the tool reached the gate, the run stops: "the model asked for refund_order, a tool under [agent] tools, and the agent sent the model an answer to that call, though no call to refund_order reached the gate".
   This finds the tool wherever it was held, on an object or in a partial too, but only after the call: if the agent ran the tool, it ran for real, mocked or not.
   It stops the whole test, as the budget does: no other run, row or test starts, and runs already going are stopped.
   A real tool call running in one of them is cut off where it is, so its side effect may be partial (a function or script run; a service finishes the call it is making).
   So the tool runs for real once in each run that reached it before the stop: once with `parallel = 1`, and in at most N runs with `parallel = N`.
   `parallel` defaults to 4 for a function or script agent and to 1 for a service, so with the default up to 4 runs of a function or script agent can each reach the tool.
   A reply that calls it several times runs each call before the answer goes back.

Both hold for every listed tool, mocked, refused or under `real`.
Each ends the run as "refused call": the record has a refused `tool:refund_order` line, marked `by_config`, whose `mistake` is the message, and the exit code is 2.
Its reason is `held` for the first check, which ends the row, and `skipped_gate` for the second, which ends the whole test: `--json` shows `stopped_by` as `skipped_gate`, and the report says "a call to a listed tool skipped its gate, so the test stopped before any other run started; rows without runs have no result".
The fix is the same: call the tool through its module when the agent calls it, such as `tools.refund_order(...)` or `getattr(tools, name)(...)`, and keep names, not functions, in a registry.
The scan reads only those five container types and their subclasses: a `types.MappingProxyType`, a `collections.UserDict` or `UserList`, or another mapping or sequence is not read, and neither is an object or a closure.
What neither check finds is on [Limits](limits/calls.md#tools-and-frameworks).

## What a model request may do

Model calls run for real, because they are what is being tested.
Everything around them is checked:

- A hosted MCP server can change data at the provider, where no gate can see it. A request that offers one is never sent unless you list it as `hosted:mcp/<label>` under `real`.
- A tool of a type Scrimmage does not know stops the test, so a new provider feature costs a table update, never a safety gap.
- A tool the model is offered that no gate sees could run for real unchecked, so the request is not sent and the test stops.
- A gated chat request whose body Scrimmage cannot read is refused, because the tools in it cannot be checked.
- When a fault names a model, a gated call its label names with no model name Scrimmage can read is refused with `unreadable_model`, because the fault could hit the wrong call. See [Failing one model](model-faults.md#a-request-with-no-name-scrimmage-can-read).
- Any other write to a model host, such as starting a fine-tuning job, is a gated web request, so it is refused unless `real` lists it.
- A gated model call redirected to a host that is not a model host is refused, so it cannot leave the budget behind. If your gateway really does redirect to another host, name that host under `model_hosts`.

## What a web request may do

A web request through httpx or httpx2 is decided by its method, its path and the host in its own URL.

| Web request, not mocked | Listed under `real` | What happens |
|---|---|---|
| `GET` or `HEAD` | either way | Runs for real |
| `POST`, `PUT`, `PATCH`, `DELETE` or any other method | yes | Runs for real |
| `POST`, `PUT`, `PATCH`, `DELETE` or any other method | no | Refused; the run stops as "refused call" |

Each hop of a redirect is decided on its own, so a redirect cannot turn a read into a write that goes unchecked.
A refusal here ends the run, as it does for a tool.

A web `GET` or `HEAD` runs for real, even when the service changes data on it, so mock a `GET` that writes.

*Checked by: `tests/test_web_requests.py::test_get_and_head_run_for_real`, `tests/test_web_requests.py::test_every_method_but_get_and_head_is_refused`*

Other HTTP libraries are not gated.
Only your listed tools guard a write sent with one: a gated tool under `tools` that is neither mocked nor under `real` never runs when the agent calls it through its module, so the write inside it never happens.
A run that sends a request through http.client, requests, urllib3, urllib.request or aiohttp says so in the report, with the library, the host and the method.
A write sent that way is not stopped.
A raw socket, pycurl or grpc is not reported at all.
See [Limits](limits/calls.md#web-requests-and-recorded-mocks).

## What an MCP tool may do

A gated MCP tool call is refused unless a test mocks it or `real` lists it, like a Python tool.

| MCP tool call, not mocked | Listed under `real` | What happens |
|---|---|---|
| `mcp:docs/search` | yes | Runs for real |
| `mcp:docs/delete_doc` | no | Refused; the run stops as "refused call" |

A gated tool the server marks as read-only is refused all the same, because that mark is only a hint from the server.
The refusal says so.
A refusal happens at the MCP gate, so over streamable HTTP the server never sees the call.
Requests that are not tool calls, such as `tools/list`, pass; a gated request Scrimmage does not know is refused. See [MCP tools](mcp.md).

Some of the requests that pass can still do harm.
`resources/read`, `prompts/get`, `completion/complete` and `resources/subscribe` run code on the server, and a server can do anything in that code, such as count a read or send an email.
Scrimmage does not stop them, because nothing marks which ones are safe.
Each one leaves a line in the record with the action `real`, so you can see that it happened.
If a stray one would do real harm, point the test at a server that cannot do it.

If a label such as `mcp:search` could mean a tool on two servers, the test stops at the first call after both servers are known, so from then on a read on one server cannot be taken for a write on another.
A call made before the second server was listed or called goes by that label. See [Limits](limits/calls.md#mcp-tools).

## Child processes

The rules above reach every process that joined the run, so a child's gated `refund_order` is refused like your program's, and the refusal ends the run.
A forked child's refusal reaches the runner before the error reaches your code, so it is not lost when the child ends with `os._exit`.
A child that cannot get its plan refuses each call, and the run is an infrastructure error.

A Python child that would not join, because it has its own environment or a flag such as `-I`, is a gated start and is refused where it starts, unless `real` lists `process:python`.
Every other program start in a run is a gated start too, as it is in a service: it is refused unless `real` lists `process:<program>`, such as `process:sh` or `process:rg`.
That covers `subprocess`, `os.system`, `os.popen`, `os.exec*`, `os.spawn*`, `os.posix_spawn`, `os.posix_spawnp`, `pty.spawn` and `asyncio`'s `create_subprocess_exec` and `create_subprocess_shell`, with `shell=True` or not.
Only the start itself is decided: `process:sh` lets every shell command through, whatever the command, so list it only if every command the agent can run is safe.
A start is decided by the program's name, whether or not Scrimmage can find the file, since the child may search another `PATH`.
A program the run's own Python starts and that joins the run is not decided, since its own calls are.
A start made from outside Python, such as `env -i python x` run by a shell script, is not seen. See [Limits](limits/agents.md#a-function-or-a-script-agent).
A tool listed under `real` that starts a program, such as an agent's shell tool, needs the program listed too.
`scrimmage init --probe` decides none of these, so a probe is not stopped by a start before the first model request.

So a rerun never reaches a write through a gated child: the child joins and is refused, or never starts.
The exceptions are all in [Limits](limits/agents.md#a-function-or-a-script-agent) and [Limits](limits/calls.md).

A program on another Python is not gated, and it may be something unrelated, such as `pip`, so it is decided as any program is: it runs only if `real` lists it, such as `process:python` or `process:pip`.
Once listed it runs untouched. It cannot import a module that holds a tool under `tools`, or run that file: the import fails or the program stops, and the run ends as "refused call".
A web request or an MCP call from a program on another Python is not stopped. See [Limits](limits/agents.md#a-function-or-a-script-agent).

## An agent inside a web service

In a service, a run is one request in a process that serves many others, so nothing a run does may reach another process.
Every program a service run starts is a gated start and is refused until `real` lists it, with the exact line to add in the error, the setup request's message and the report, such as:

```text
kubectl was started inside a test run, and service runs refuse every process start. Add "process:kubectl" to [agent] real if it is safe.
```

The setup request finds such a start before any run and stops the test with exit 2, naming the entry.
These are refused under a run too, with no entry that lists them:

- a fork: `os.fork`, `os.forkpty`, and so `pty.spawn` and `os.spawnv`;
- `multiprocessing`'s `Process.start`, and a manager's start;
- the sends of `multiprocessing`'s `Queue`, `JoinableQueue` and `SimpleQueue`, and of loky's `Queue` and `SimpleQueue` (`put` and `put_nowait`), and of a `Pipe`'s connection (`send` and `send_bytes`), a manager's proxy calls included;
- a process pool's task, on `Pool` and on `ProcessPoolExecutor` and loky's, a `Pool`'s making, and their `close`, `terminate` and `shutdown`;
- a subinterpreter: `InterpreterPoolExecutor.submit`, `Interpreter.exec`, `call` and `call_in_thread`, and a subinterpreter queue's `put`.

A queue's feeder thread sends only the items a decided `put` added, by identity.
Their contents at pickling time are not checked: an item a run changes while it waits in the buffer is sent as changed.
A send made while an item is pickled, such as one a reducer makes, is decided as any other send.
An item put in a queue's buffer some other way is a gated send and is refused when the feeder reaches it, even after the run closed, and every run open at that moment is told.

Any other way to reach another process is not gated, such as shared memory, a signal or a socket of your own. See [Limits](limits/agents.md#an-agent-inside-a-web-service).

Python's resource tracker, which `multiprocessing` needs for its locks, queues and shared memory, is started once, before any request, in the process that serves the app as it loads it, or in uvicorn's supervisor before it starts its workers, so a run that makes a lock starts nothing.
A Python that only inherits the service's settings and never serves starts no tracker.
A start of a tracker after that, such as a relaunch after it was killed, is a start of this Python like any other: refused under a run, and under the outside rules unless `background_real` lists it.
The helpers `multiprocessing` and loky start for themselves, the resource tracker and the forkserver, run with Scrimmage off, and so does a worker the forkserver forks for your code.
Under a run each such start is gated and refused before it is made, so a process with Scrimmage off never holds a run.

Listing a program makes every call to it real.
There is no matching on arguments: `process:kubectl` lets `kubectl delete` through as much as `kubectl get`.
List a program only if every way the agent can call it is safe against the systems the test can reach.

An MCP server over stdio that the agent starts inside a request is such a start too: list it as `process:<command>`, such as `process:npx`, under `real`.
A server started once, at the service's startup, is started outside any run and needs no entry; its tool calls are gated either way.

A request with no run header reaches the app untouched, and so do its calls.
Work outside any request, while a run is open, follows the outside rules on [An agent inside a web service](services.md#work-outside-any-request).

## A fault sends nothing

The fault is decided before mocks and `real` are read, so a fault on a call the test would refuse, such as an unlisted web write, still runs nothing.
Which faults send nothing, and the tests that check it, are on [Security](security.md#a-fault-sends-nothing).
A faulted model call holds nothing and costs nothing.

## The budget

A test has a budget, $5 unless you change it. When the runner cannot be reached to check it, the gated call is refused rather than sent.
See [The budget](budget.md).

The Scrimmage MCP server adds guards for a coding agent that runs tests: every `test` and `record` call names a `max_cost_usd` the person approves, the server checks the file before any spend, refuses a file with no budget, keeps a ceiling for the session, and runs one spend at a time.
They stop accidents, not a coding agent with a shell; see [Driving Scrimmage from a coding agent](mcp-server.md#the-guards).

## A misspelled tool stops the run

The rule covers every tool a gate reaches: the ones listed under `tools`, and LangChain tools, which need no list.

If `tools` names a function, a class, a method or a module that does not exist, or a name that is not a function or a method, the run stops as a test mistake.
Otherwise a typo such as `refund_ordr` would leave the real `refund_order` running with no gate.

## What the gates assume

Scrimmage stops ordinary code from running a write through a gated call by accident; what is not gated is on [Limits](limits/calls.md).
It runs inside your program, so it cannot stop code written to get around it.
Code that deliberately works around a gate, or calls the plain function directly, is outside what it covers.
So a test is not a sandbox.
If one stray call to a tool would do real harm, make that tool unreachable from the test environment, with test credentials or a network that cannot reach the real system.

## The init probe

`scrimmage init` reads your code and runs none of it.
The entry point in a draft is init's guess, and a guess is never run.
`scrimmage init --probe module:function` runs the function the team names, up to the first model request that offers tools (passing up to 5 that offer none), which is gated and refused before it is sent.
After any refusal the process ends, so code that catches one runs no further.
The probe has no tool list yet, so a plain tool function your code calls before that request runs for real, as an unlisted function does.
Code that runs after a passed request, which got a canned reply, also runs for real.
The command says so every time.
A program your code starts before that request, or after a passed one, such as a shell, runs for real too, as the probe decides no program start.
See [Drafting a test file](init.md#what-the-probe-can-do).

## Staying out of production

In production you start your agent the usual way, and Scrimmage is never loaded.
What switches the SDK on, and the tests that check it, are on [Security](security.md#staying-out-of-production).
The SDK prints that it is active when a test run switches it on.
A child process that joins prints nothing, and the record lists it.

## scrimmage.toml runs code

`function` names code that runs, so treat `scrimmage.toml` like code.
What that means for a pull request is on [Running Scrimmage in CI](ci.md#scrimmagetoml-runs-code).

## Records

Records stay on your machine and are readable only by you.
What they keep, what is removed from them, and what is not, is on [Security](security.md#records).

## Recording

`scrimmage record` writes replies from your real systems into a file meant for git.
It runs only what `scrimmage test` runs: every refusal, the budget and each gate work the same, and a gated write tool without a mock is refused.
Credential, metadata and secret-store requests are never written, values go through the secret patterns and a key-name rule, and every record prints a warning that the mocks can hold customer data.
See [Recording replies](recording.md).
