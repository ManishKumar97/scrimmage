# A command-line agent

Some agents are not a function.
They are a program you start with a question, such as `python bot.py "Where is order 1234?"`, that prints its answer and ends.

Scrimmage starts that program itself, once per run, and changes nothing in your code.
[A script and its child process](../examples/script-agent.md) is a complete project with its output.

## The command

Write the command under `[agent]`, in place of `function`, with `{question}` where the question goes:

```toml
[agent]
command = "python bot.py {question}"
tools   = ["acme.tools:get_order", "acme.tools:check_inventory", "acme.tools:refund_order"]
real    = ["tool:check_inventory"]

[[test]]
name     = "order-status"
question = "Where is order 1234; rm -rf ~"
expect   = ["shipped"]
```

Scrimmage splits the command into arguments when it reads the file, the way a shell splits words, so quotes work as usual.
Then it puts the question into its argument.
No shell is ever involved, so the question above reaches `bot.py` as one argument, `sys.argv[1]`, and `rm` never runs.

`{question}` is the question, and the command must hold it.
It can sit inside an argument, as in `--ask={question}`.
`${NAME}` is filled in from the environment, after the command is split, so a value with a space stays one argument.
See [Placeholders](../reference/config/index.md#values-from-the-environment).

The program runs in the folder that holds `scrimmage.toml`.
`python` is found on your `PATH`, so run `scrimmage test` in the environment your agent runs in.
If that Python has no Scrimmage installed, the program stops before your agent runs, and the run is an infrastructure error.

### Wrappers

A wrapper such as `uv run python bot.py {question}` or `sh run.sh {question}` is fine.
A wrapper that is itself a Python program with no Scrimmage is not.
`poetry run python bot.py {question}` stops with exit code 3, because `scrimmage-run` becomes poetry, which is then the program under test on a Python with no Scrimmage.
Put that line in a shell script, with no `exec`, and write `sh run.sh {question}`.

The program under test is **the first Python in the run that has Scrimmage installed**.
It claims the run.
A Python before it with no Scrimmage, such as a tool in your shell script or a package build `uv run` starts, runs as usual.
If no Python ever claims the run, nothing was tested, and the run is an infrastructure error.

Python after the claim is a child.
So with `python pre.py; python bot.py` in a wrapper, `pre.py` is the program under test and `bot.py` is a child: no fault fires in it.
Write that as `python bot.py` with `pre.py` started by `bot.py`, or run the step before `scrimmage test`, or set `children = true`.

### Where the tools live

Listed tools must live in a module your program imports.
A tool defined in `bot.py` itself, or in the module of `python -m`, runs as `__main__`, is never imported and cannot be gated, so the run stops and says to move it.
That check reads Python's own command line, so it does not see a file another program runs for you, such as `python -m cProfile bot.py` or `runpy.run_path("bot.py")`.
Such a tool writes for real: see [Limits](../limits/agents.md#a-function-or-a-script-agent).
A tool's file is gated under any name it is imported by, so `tools` and `deep.tools` are the same tool.

## The answer

Scrimmage takes the answer from one of two places:

1. **The answer file.** A test sets `SCRIMMAGE_ANSWER_FILE`. If your program writes its answer to that path, the file is the answer, whole.
2. **The last printed line.** With no answer file, the answer is the last line your program printed to standard output that is not blank, if it ended with exit code 0.

Standard error is never the answer.
What the program prints goes to `scrimmage-runs/<time>/<run>.out`, and standard error to `<run>.log`.

The last printed line is the last line in the file, whoever wrote it, because your program and its children share one output.
So a child that prints after your program gives the run the child's line as its answer.
Scrimmage cannot tell: nothing is recorded to say so.
To avoid it, print the answer last, stop the child from printing, or write the answer file.

An answer over several lines needs the answer file too, as only the last line is read, and only that line is [judged](../judging.md).
Scrimmage reads the last 1 MiB of what your program printed, so a last line longer than that is judged on its final 1 MiB.
Use the answer file for a longer one.
A line ends only at a newline.

```python
import os

path = os.environ.get("SCRIMMAGE_ANSWER_FILE")
if path:
    with open(path, "w") as out:
        out.write(answer)
```

A program that ends with exit code 0 and gives no answer counts as crashed, so its run fails.

## Child processes and stopping

[Child processes and how a run stops](child-processes.md) covers what happens to a program your script starts, and what happens at `run_timeout`.
A function agent has the same rules.

## Running it by hand

`scrimmage-run` is the command Scrimmage starts your program through, and you can put it in front of any command, as in `scrimmage-run python bot.py "Where is order 1234?"`.
Without a test running it changes nothing.
See [Commands](../reference/cli/scrimmage-run.md).
