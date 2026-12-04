# scrimmage-run

`scrimmage-run` runs a command with Scrimmage's startup folder first on Python's path, and becomes that command.

## Usage

```text
usage: scrimmage-run command [args...]
```

## Description

It puts the folder that [`scrimmage path`](scrimmage-path.md) prints first on `PYTHONPATH`, then replaces itself with your command, so the command keeps its arguments, its process id and its exit code.
`scrimmage test` starts every run through it, and you can put it in front of a command yourself, in a script or a container's start line.
On its own, with no test running, it changes nothing: the startup file does nothing unless a test switched Scrimmage on.
It reads and writes no file, makes no model call and no connection, and costs $0.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | As the first argument, print the usage and exit 0. After the command's name, `--help` belongs to the command. |
| `--` | | As the first argument, end the options and drop the `--`, so the next word is the command even if it starts with a dash. With nothing after it, print the usage and exit 2. |

## Arguments

| Argument | Default | Description |
|---|---|---|
| `command` | required | The program to run, looked up on `PATH`. |
| `args...` | none | Its arguments, passed on unchanged. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | `--help` was the first argument. |
| 2 | No command was given. |
| 126 | The command was found but cannot be run. |
| 127 | The command was not found. |
| other | The command's own exit code, because `scrimmage-run` has become the command. |

## Examples

### Run a command

```text
$ scrimmage-run echo hello
hello
$ scrimmage-run python -c 'import sys; sys.exit(7)'
$ echo $?
7
```

### Start a web service through it

```text
$ scrimmage-run uvicorn shop.service:app --port 8765 --loop asyncio
```

Each process that loads the app prints `scrimmage: active in service mode (pid N)`.
A service with a mistake in its Scrimmage environment stops before it listens and says why.

### A command that cannot start

```text
$ scrimmage-run nosuchcmd
scrimmage-run: cannot run nosuchcmd: No such file or directory
$ echo $?
127
$ scrimmage-run ./noexec.sh
scrimmage-run: cannot run ./noexec.sh: Permission denied
$ echo $?
126
```

## Files and network

It runs nothing but your command, and opens no file and no connection of its own.
It sets `PYTHONPATH` and, if unset, `SCRIMMAGE_ROOT_PID` in the command's environment.
See [Security](../../security.md) for what the startup file does inside your command.

## See also

- [scrimmage path](scrimmage-path.md) prints the folder it puts on `PYTHONPATH`.
- [An agent inside a web service](../../agents/service.md) starts a service through it.
- [A command-line agent](../../agents/script.md) explains how a test starts a script.
