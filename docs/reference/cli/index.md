# Commands

`scrimmage` is the command line of Scrimmage.
It checks a `scrimmage.toml`, runs the tests in it, records real replies as mocks and reads the results.
`python -m scrimmage` is the same command, on the Python that runs it.

## Usage

```text
usage: scrimmage [-h] [--version]
                 {test,check,record,schema,init,show,prices,cert,path} ...
```

## Global options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the commands, then exit 0. Every command takes `-h` too. |
| `--version` | | Print the version and the build on one line, then exit 0. |

```text
$ scrimmage --version
scrimmage 0.1.0 (commit affa0d3effaf, clean)
```

The line ends with the commit the build was made from, and says `dirty` when the files had edits.
It says `(commit unknown)` when the build has no commit.
The runner and the SDK in a service must run the same version, so compare the second word of the line.

Run with no command, `scrimmage` prints the usage and exits 2.

## The commands

| Command | What it does |
|---|---|
| [`scrimmage test`](scrimmage-test.md) | Run every test in `scrimmage.toml` and print how each row did. |
| [`scrimmage check`](scrimmage-check.md) | Check `scrimmage.toml` without running anything. |
| [`scrimmage record`](scrimmage-record.md) | Run each test's baseline and write its real calls as mocks. |
| [`scrimmage init`](scrimmage-init.md) | Draft a `scrimmage.toml` by reading your code, or write the example. |
| [`scrimmage show`](scrimmage-show.md) | Say what happened in a finished test. |
| [`scrimmage prices update`](scrimmage-prices-update.md) | Fetch the newest model prices. |
| [`scrimmage cert`](scrimmage-cert.md) | Make the certificates for a service in a container. |
| [`scrimmage schema`](scrimmage-schema.md) | Print the JSON Schema of `scrimmage.toml`. |
| [`scrimmage path`](scrimmage-path.md) | Print the folder `scrimmage-run` puts first on `PYTHONPATH`. |

## Other commands

Two more commands are installed with Scrimmage.

| Command | What it does |
|---|---|
| [`scrimmage-run`](scrimmage-run.md) | Run a command with Scrimmage's startup folder first on `PYTHONPATH`. |
| [`scrimmage-mcp`](scrimmage-mcp.md) | Run the Scrimmage MCP server for a coding agent. |

## The `--json` flag

`scrimmage test`, `check`, `record`, `init` and `show` take `--json`.
They then print exactly one JSON document on standard output and nothing else, and standard error stays empty unless Python itself fails.
Once Scrimmage has started, Ctrl-C or SIGTERM still prints the document, with exit 3; a signal before that, while Python itself starts, ends the process with no document.
A signal after the command's result is settled is ignored, so the exit code always equals the document's `exit`.
Called from Python, signal handling needs the main thread; from another thread, a signal does not stop the run, so wait for it.
A mistake in the command line itself, such as an unknown flag, is still text on standard error, with exit 2.
[JSON output](../../json-output.md) describes every field.

## See also

- [Configuration](../../configuration.md) lists every key of `scrimmage.toml`.
- [Quickstart](../../quickstart.md) runs the commands on a bundled example.
