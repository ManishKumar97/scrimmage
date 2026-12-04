# scrimmage check

`scrimmage check` checks a `scrimmage.toml` the way `scrimmage test` does before its first run, and runs nothing.

## Usage

```text
usage: scrimmage check [-h] [--json] [--runs N] [--service]
                       [--max-cost-usd USD]
                       [path]
```

## Description

It reads the test file and nothing else: it starts no program and no control server, makes no model call and makes no `scrimmage-runs/` folder, so it costs $0.
It catches every bad key, value and label, a tool name that is not in `tools`, a `command` it cannot find, a fault word the row's provider can never take, and a row no answer can pass.
A file that `scrimmage check` passes is one `scrimmage test` starts.
It does not import your code, so a misspelled import path such as `acme.tools:get_ordr` is found when the first run imports the module.
Each problem goes to standard error, one line each, and the last line goes to standard output.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |
| `--json` | off | Print one JSON document. See [JSON output](../../json-output.md#scrimmage-check-json). |
| `--runs N` | the file's `runs` | Count the runs `scrimmage record --runs N` would start, and check `N` as `record` does. |
| `--service` | off | After the file passes, probe the [service](../../services.md) the file names and print what it reports. It sends no run and makes no model call. |
| `--max-cost-usd USD` | the file's `max_cost_usd` | Check `--runs N` under this cap, as `record --runs N --max-cost-usd USD` would run. `budget_usd` in the summary stays the file's own cap. |

## Arguments

| Argument | Default | Description |
|---|---|---|
| `path` | `scrimmage.toml` in the current folder | The test file. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The file is valid. With `--service`, every line of the report is good; a warning, such as a notice the service holds, still exits 0. |
| 2 | A mistake in the file, or a file that cannot be read. With `--service`, the tools the service gates are not the file's, or the service's SDK is another version. |
| 3 | Scrimmage itself failed while reading the file. With `--service`, the service is not gated, cannot reach the control server, or its clock and this machine's differ by more than 60 seconds; with `start`, the copy exited or did not answer in 30 seconds. |

With `--service`, each line is judged on its own, and the exit code is that of the first problem, in the order of the lines.

## Examples

### Check a file

```text
$ scrimmage check
scrimmage check: scrimmage.toml is valid: 1 test, 2 rows, 6 runs, 1 tool, no budget
```

### Check the bundled example

```text
$ scrimmage init --example
...
$ cd scrimmage-example
$ scrimmage check
scrimmage check: scrimmage.toml is valid: 1 test, 2 rows, 6 runs, 3 tools, a budget of $5, OpenAI prices as of 2026-12-01, Anthropic prices as of 2026-11-25
```

### Count the runs of a recording

```text
$ scrimmage check --runs 5 --max-cost-usd 2
scrimmage check: scrimmage.toml is valid: 1 test, 2 rows, 5 runs, 1 tool, no budget
```

### A mistake in the file

```text
$ scrimmage check
scrimmage: [[test]] 1 runs: unknown setting; see https://manishkumar97.github.io/scrimmage/configuration/
scrimmage check: 1 problem; nothing was run
$ echo $?
2
```

### Probe a service

`--service` starts the control server for the length of the command and sends the probe.
With `start` in the file, it starts its own copy of the service, probes it and stops it.
If the service's ping times out or is refused, the probe is asked again for up to 30 seconds.

```text
$ scrimmage check --service
scrimmage: waiting for 127.0.0.1:54355 to listen
scrimmage check: scrimmage.toml is valid: 1 test, 1 row, 3 runs, 1 tool, no budget
the service starts with: uvicorn shop.service:app --port {port} --loop asyncio
service     POST http://127.0.0.1:54355/chat   gated (starlette, asgi), pid 2916242
version     scrimmage 0.1.0 in the service and here
python      3.11.17 (main, ...) at /home/me/shop/.venv/bin/python
tools       get_order   (match the file)
control     http://127.0.0.1:46869 reached, no TLS, on this machine, this runner, 16 ms
notices     none
```

## Files and network

It reads `scrimmage.toml` and the price file, and writes nothing.
Without `--service` it makes no connection.
With `--service` it opens a local control server and connects to the service's address from the file.
See [Security](../../security.md) for every connection.

## See also

- [scrimmage test](scrimmage-test.md) runs the file.
- [scrimmage record](scrimmage-record.md) uses `--runs` and `--max-cost-usd` the same way.
- [An agent inside a web service](../../services.md) explains what `--service` checks.
- [Configuration](../../configuration.md) lists every key the check reads.
