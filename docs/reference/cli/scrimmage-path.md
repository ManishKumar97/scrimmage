# scrimmage path

`scrimmage path` prints the folder that [`scrimmage-run`](scrimmage-run.md) puts first on `PYTHONPATH`.

## Usage

```text
usage: scrimmage path [-h]
```

## Description

It prints one line: the absolute path of a folder that holds one file, Scrimmage's startup file.
It reads no file and no environment variable, needs no token, and prints nothing else, so `PYTHONPATH=$(scrimmage path)` works in a shell.
Use it when a start line cannot go through `scrimmage-run`, such as a Kubernetes manifest, which sets that path itself.
It makes no model call and no connection, and costs $0.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |

## Arguments

None.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The path was printed. |
| 2 | The folder is not a real folder on disk, as in a zipped install. Install `scrimmage` from its wheel. |

## Examples

### Print the folder

```text
$ scrimmage path
.../scrimmage/_boot
```

### Put it first on the path in a shell

```text
$ PYTHONPATH=$(scrimmage path) python -c "import os; print(os.environ['PYTHONPATH'])"
.../scrimmage/_boot
```

## Files and network

It checks that the startup file exists in the folder, and writes nothing.
It makes no connection.
See [Security](../../security.md) for what the startup file does.

## See also

- [scrimmage-run](scrimmage-run.md) puts the same folder first on `PYTHONPATH` and runs a command.
- [An agent inside a web service](../../agents/service.md) sets the path in a start line you cannot change.
