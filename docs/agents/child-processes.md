# Child processes and how a run stops

This page is for a function agent or a command-line agent that starts other programs.
It says which of them join the run, which are refused, and how Scrimmage stops them all.
An agent inside a [web service](../services.md) has its own rules for process starts; see [Safety](../safety.md#an-agent-inside-a-web-service).

## Child processes

Most Python programs your agent starts inherit Scrimmage's environment.
What happens next depends on which Python they run.

| The child runs | What happens |
|---|---|
| The same Python as your program, by any name, such as `python3` | It joins the run |
| Another Python, even another venv on the same binary | It runs untouched and prints nothing, unless it imports a tool under `tools` |
| Another Python, with `children = true` and Scrimmage installed | It joins the run |

A child that joins gets the same mocks and safety rules, and its calls go into the same record.
So a child's `refund_order` is refused, and the refusal ends the run as if your program had made the call.

A child that joins prints nothing, so it adds nothing to its parent's output, and a stdio MCP server's protocol stream stays clean.
It fetches the plan at its first gated call, so a short command sends no request at all.
It does load the SDK: a Python that joins and does nothing takes about 90 ms, against about 10 ms without Scrimmage.

The first time a process writes a record line, the record says what it is: a line with the notice `process`, holding its interpreter, its command line and its parent's process id.
Known secret patterns are removed from the command line, and it is cut to 1000 characters.
Each call's line carries its own process id, so you can tell who made it.

If a child cannot get its plan, its gated call is refused and the next one tries again, and the run is an infrastructure error, as that says nothing about your agent.

### A Python child Scrimmage cannot reach

A child with its own environment, such as `env={"PATH": ...}`, never runs Scrimmage's startup file, and neither does one started with `python -I`, `-E` or `-S`.
Its writes would run with no gate and no line.
So every process that joined watches what it starts, through Python's audit hook.
A start of this run's Python that would run blind is refused where it is made.
`subprocess.run` raises `ScrimmageRefused`, the run ends as "refused call", and the record has a line labelled `process:python`.

The message gives the fix.
Pass `env={**os.environ, ...}` so the child joins, or list `"process:python"` under `real` if a blind child is safe.
A listed one leaves a `real` line.

A program that is not this run's Python is decided as a start of its own, whatever its environment.
That covers a shell, `rg`, `git`, or a Python elsewhere that has its own environment, such as a venv with its own `pyvenv.cfg`, even one made from the same binary.
It is refused unless `real` lists `process:<program>`, such as `process:sh`, exactly as in a [service](../services.md), and the record has a line with that label.
`subprocess.run(["sh", "-c", "echo hi > marker"])`, `subprocess.run("echo hi", shell=True)` and `os.system("echo hi")` all start `sh`, so they all need `process:sh`, and that lets any shell command through.

The binary your venv was made from, run directly, counts as this Python, so with a clean environment it is refused as a blind child.
A stdio MCP server started by the MCP library on this Python passes on the library's small default environment, because the MCP gate decides what it is asked.
One started by another program, such as `npx`, is a start like any other and needs `process:npx`.
Only starts made from Python are seen.
See [Limits](../limits/agents.md#a-function-or-a-script-agent).

### A tool on another Python

A Python that is not the run's cannot be gated, but `tools` still names what must not run.
So when a program on another Python imports a module that holds a listed tool, the import fails with an `ImportError` that says why.
The tool never runs, the run ends as "refused call", and the record has a line with the notice `other_python` holding that program's details.
A tool in the file that program runs, or imported by a shorter name, is stopped the same way.
Every other program on that Python runs as if Scrimmage were not there.

### Faults in children

A fault fires only in the program Scrimmage started, because each process counts its own calls, so "the third call" would mean something different in each.
In a child the same call gets its mock, or follows the safety rules.

Set `children = true` to fire faults in children too.
Then `first 1` fires once in each process, not once in the run.
The same setting lets a child on another Python join, if it has Scrimmage installed.

### Forked children

`os.fork` and `multiprocessing` work the same as a child you start.
A forked child sends each record line as it makes it, so a line is not lost when `multiprocessing` ends its worker with no exit steps.
Its refusal reaches the runner before the error reaches your code.

The other start methods of `multiprocessing`, `spawn` and `forkserver`, start a new Python with your program's environment, which joins as a child.
They start it in a way no audit event reports, so if your code has removed `PYTHONPATH` from `os.environ`, that child runs blind.
See [Limits](../limits/agents.md#a-function-or-a-script-agent).

### MCP servers over stdio

A stdio MCP server you start with `env={**os.environ}` is a child like any other.
On your Python it joins, so its own tools and web requests follow the test, and it prints nothing to the stream that carries the protocol.
On another Python it serves untouched, even on `mcp` 1.x.

The MCP library's default gives a server a small clean environment, so such a server does not join.
It starts all the same, and the MCP gate decides every call to it.

## How a run stops

At `run_timeout`, or when a refusal ends a run, Scrimmage sends SIGTERM to the run's process group, which holds your program and every child it started.
After five seconds it sends SIGKILL to whatever is left.

The SDK handles SIGTERM in each process that joined.
It sends its last record lines, marks any call still going on as stopped, and then ends the program as Python would have without Scrimmage.
So no `finally` block or `atexit` function runs, and the exit status says SIGTERM.
A program with its own SIGTERM handler replaces the SDK's, and then it decides what happens.

A child still running when your program ends is stopped the same way.
A daemon that starts its own session leaves the group.
After the group stops, Scrimmage finds it by the exact `SCRIMMAGE_RUN` in its environment, kills it, and records a `left_group` line, and the run table prints a note.
See [Limits](../limits/agents.md#a-function-or-a-script-agent).

A call still going on when your program exits normally, on a daemon thread, gets its line too.
