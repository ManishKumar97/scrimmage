# scrimmage init

`scrimmage init` writes a first `scrimmage.toml` for the agent in a folder, or writes the example order bot with `--example`.

## Usage

```text
usage: scrimmage init [-h] [--out OUT] [--probe MODULE:FUNCTION] [--example]
                      [--json]
                      [folder]
```

## Description

Without `--example` it reads the Python code under the folder with `ast`, imports nothing and runs nothing, unless you pass `--probe`.
It writes a draft with no real tools, no test and no mock, and never replaces a file that exists.
The entry point in the draft is a guess, and a guess is never run.
With `--example` it reads no code: it writes the example order bot and its `scrimmage.toml` into a new or empty folder, and never replaces a file.
Neither form calls a model itself, but with `--probe` your function runs, and a paid call through a library Scrimmage does not gate is not seen, so a probe can cost money.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |
| `--out OUT` | `scrimmage.toml` in the folder | The file to write. It is never replaced. `--example` takes no `--out`. |
| `--probe MODULE:FUNCTION` | off | Run only this function, up to the first model request that offers tools, which is refused before it is sent, and read the tools it offers. A value that is not `module:function` exits 2 and runs nothing; `--json` never turns it on, and `--example` takes none. |
| `--example` | off | Write the example order bot and its `scrimmage.toml`, the files the [quickstart](../../quickstart.md) uses, instead of reading code. |
| `--json` | off | Print one JSON document. With `--example`, `example` in it names the `folder` and its `files`. See [JSON output](../json/commands.md#scrimmage-init-json). |

## Arguments

| Argument | Default | Description |
|---|---|---|
| `folder` | the current folder; with `--example`, `scrimmage-example` | The folder to read. With `--example`, the new folder to write. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | A draft was written with an entry point, or the example was written. |
| 2 | No entry point was found, the target file exists, `folder` is not a folder, a `--probe` value is not `module:function`, or the folder for `--example` is not new or empty. |
| 3 | Scrimmage's own failure, or the probe's infrastructure error. |

## Examples

### Write the example

```text
$ scrimmage init --example
scrimmage init --example: wrote 4 files in scrimmage-example
  scrimmage-example/scrimmage.toml
  scrimmage-example/acme/__init__.py
  scrimmage-example/acme/agent.py
  scrimmage-example/acme/tools.py
next: cd scrimmage-example, then run scrimmage check
```

Run it a second time and nothing is written:

```text
$ scrimmage init --example
scrimmage: scrimmage-example is not empty, and scrimmage init --example never replaces a file; name a new or empty folder
```

### Draft a file for your own agent

```text
$ scrimmage init
scrimmage init: read 3 Python files under . without importing them
entry point (a guess): acme.agent:answer (one argument, named question, in a module that imports openai and builds a model client)
probe: not run; to find the tools the model is offered, choose the function to run and name it: scrimmage init --probe module:function --out another.toml
tools: 0 found by reading the code
wrote scrimmage.toml
next: write one [[test]] with a question and its expect, list the tools that are safe to run for real under real, then run scrimmage check
```

### Never replace a file

```text
$ scrimmage init
scrimmage: scrimmage.toml exists, and scrimmage init never replaces a file; use --out
nothing was written
```

## Files and network

It reads every `.py` file under the folder, skipping `.venv`, `venv`, `site-packages`, `node_modules`, `scrimmage-runs` and hidden folders.
It writes `scrimmage.toml`, or the file named by `--out`; with `--example`, it writes four files into the new folder.
It makes no connection, except what the function you name with `--probe` does.
See [Security](../../security.md) for every connection.

## See also

- [Drafting a test file](../../init.md) explains what the draft holds and how the probe works.
- [Quickstart](../../quickstart.md) uses the example.
- [scrimmage check](scrimmage-check.md) checks the draft.
