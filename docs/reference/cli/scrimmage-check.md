# scrimmage check

`scrimmage check` checks a `scrimmage.toml` the way `scrimmage test` does before its first run, and runs nothing.

## Usage

```text
usage: scrimmage check [-h] [--json] [--runs N] [--service]
                       [--max-cost-usd USD]
                       [path]
```

## Description

It reads the test file and the price files, and looks up each `command` on `PATH`.
It starts no agent, makes no model call and makes no `scrimmage-runs/` folder, so it costs $0.
It catches every bad key, value and label, a tool name that is not in `tools`, a mock's `type` outside your packages, a `command` it cannot find, a flag that would skip Scrimmage's startup file, a fault word the row's provider can never take, and a row no answer can pass.
A file that `scrimmage check` passes is one `scrimmage test` starts.
It does not import your code, so a misspelled import path such as `acme.tools:get_ordr` is found when the first run imports the module.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |
| `--json` | off | Print one JSON document. See [JSON output](../json/commands.md#scrimmage-check-json). |
| `--runs N` | the file's `runs` | Count the runs `scrimmage record --runs N` would start, and check `N` as `record` does. |
| `--service` | off | After the file passes, start the control server, probe the [service](../../agents/service.md) the file names and print what it reports. With `start` in the file it also starts, probes and stops its own copy. It sends no run and makes no model call. |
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
| 3 | Scrimmage itself failed while reading the file. With `--service`, the service is not gated, cannot reach the control server, or its clock and this machine's differ by more than 60 seconds; with `start`, the copy exited or did not answer in 30 seconds, or in `ready_timeout` seconds if set. |

With `--service`, each line is judged on its own, and the exit code is that of the first problem, in the order of the lines.

## Examples

The examples use the `scrimmage.toml` shown on the [`scrimmage test`](scrimmage-test.md#examples) page.

### Check a file

The summary line ends the output.
If `[agent]` has no `writes`, a `note:` line follows and names the setting; the output below is from the file with its `writes = []` line removed.

```text
$ scrimmage check
scrimmage check: scrimmage.toml is valid: 1 test, 2 rows, 6 runs, 1 tool, no budget
note: order-status: no row would be checked for a write after a failed read, as [agent] has no writes; list the calls that change something, such as writes = ["tool:refund_order"], or writes = [] if there are none
```

### A mistake in the file

```text
$ scrimmage check
scrimmage: [[test]] 'order-status': tool:get_ordr names no tool in [agent] tools; the tools are get_order
scrimmage: [agent] real: tool:get_ordr names no tool in [agent] tools
scrimmage check: 2 problems; nothing was run
$ echo $?
2
```

### Check a recording before you run it

A file with a real tool and `max_cost_usd = "none"` cannot be recorded more than once:

```text
$ scrimmage check --runs 3
scrimmage: --runs 3 with no max_cost_usd would call tool:get_order for real 3 times with no limit on model spend; set max_cost_usd in [agent], or record with --runs 1
scrimmage check: 1 problem; nothing was run
$ scrimmage check --runs 3 --max-cost-usd 1
scrimmage check: scrimmage.toml is valid: 1 test, 2 rows, 3 runs, 1 tool, no budget
```

The first exits 2 and the second 0.
The summary's budget stays the file's own, here none.

### Probe a service

`--service` starts the control server for the length of the command and sends the probe.
If the service's ping times out or is refused, the probe is asked again for up to 30 seconds, or `ready_timeout` seconds if `[agent]` sets it.
With `start`, it prints the start line, as below; without it, the two variables to start the service with.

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
- [An agent inside a web service](../../agents/service.md) explains what `--service` checks.
- [Configuration](../config/index.md) lists every key the check reads.
