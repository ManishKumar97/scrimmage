# Commands

## Usage

```text
usage: scrimmage [-h] [--version]
                 {test,check,record,schema,init,show,prices,cert,path} ...
```

`python -m scrimmage` works the same way.

## Commands

| Command | Description |
|---|---|
| [`scrimmage init`](scrimmage-init.md) | Create a `scrimmage.toml` for your agent. |
| [`scrimmage check`](scrimmage-check.md) | Check `scrimmage.toml` for mistakes. |
| [`scrimmage test`](scrimmage-test.md) | Run your tests. |
| [`scrimmage show`](scrimmage-show.md) | Show what happened in a test. |
| [`scrimmage record`](scrimmage-record.md) | Record real tool, MCP and web calls as mocks. |
| [`scrimmage prices update`](scrimmage-prices-update.md) | Download the latest model prices. |
| [`scrimmage cert`](scrimmage-cert.md) | Create certificates for an agent that runs in a container. |
| [`scrimmage schema`](scrimmage-schema.md) | Print the JSON Schema of `scrimmage.toml`. |
| [`scrimmage path`](scrimmage-path.md) | Print the path of Scrimmage's startup folder. |
| [`scrimmage-run`](scrimmage-run.md) | Start an agent process that Scrimmage can test. |
| [`scrimmage-mcp`](scrimmage-mcp.md) | Start the MCP server for coding agents. |

## Options

| Option | Description |
|---|---|
| `-h`, `--help` | Show help. Every command has it. |
| `--version` | Show the installed version. |

## JSON output

`init`, `check`, `test`, `show` and `record` accept `--json`, for scripts and CI.
See [JSON output](../../json-output.md) and [Exit codes](../exit-codes.md).
