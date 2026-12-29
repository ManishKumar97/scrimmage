# scrimmage check

Check `scrimmage.toml` for mistakes without running any tests.
It does not start your agent or call a model, so it costs nothing.

## Usage

```text
usage: scrimmage check [-h] [--json] [--service] [path]
```

## Options

| Option | Description |
|---|---|
| `path` | The test file. The default is `scrimmage.toml` in the current folder. |
| `--json` | Print the result as [JSON](../json/commands.md#scrimmage-check-json). |
| `--service` | Also check that your agent's [web service](../../agents/service.md) is running and reachable. |
| `-h`, `--help` | Show help. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The file is valid. |
| 2 | The file has a mistake or cannot be read. With `--service`, it does not match the service. |
| 3 | Scrimmage failed. With `--service`, the service could not be checked. |

## Examples

### A valid file

```text
$ scrimmage check
scrimmage.toml is valid

  tests    1 test, 2 rows, 6 runs
  tools    1
  budget   $5
  prices   OpenAI 2026-12-01, Anthropic 2026-11-25
```

A row is the test with no fault, or the test with one fault.
Each row runs several times.

If `check` says that `writes` is not set, list the tools that change data under `[agent]`.
Scrimmage can then warn you when your agent changes something after a lookup failed, such as a refund for an order it could not read.

### Mistakes in the file

Every mistake is listed at once.

```text
$ scrimmage check
scrimmage: [agent] tool is not a setting. Did you mean tools?
scrimmage: [agent] runs: must be a whole number of 1 or more, got 'three'
scrimmage: [[test]] 'order-status' expect is required
scrimmage check: 3 problems; nothing was run
```

### A web service

```text
$ scrimmage check --service
scrimmage.toml is valid
...

service     POST http://127.0.0.1:54355/chat   gated (starlette, asgi), pid 2916242
version     scrimmage 0.1.0 in the service and here
tools       get_order   (match the file)
...
```

## What it checks

`scrimmage check` checks the file, not your code.
A misspelled tool or program name is reported by `scrimmage test`.

## See also

- [The scrimmage.toml file](../config/index.md)
- [scrimmage test](scrimmage-test.md)
