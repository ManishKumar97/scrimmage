# scrimmage-mcp

`scrimmage-mcp` is the Scrimmage MCP server: it lets a coding agent run `check`, `test`, `record`, `init` and `show` as tools, over stdio.

## Usage

```text
usage: scrimmage-mcp [-h] --config CONFIG [--root ROOT]
                     [--max-session-usd MAX_SESSION_USD] [--allow-no-budget]
                     [--allow-probe] [--call-timeout CALL_TIMEOUT]
```

## Description

It is installed with the `mcp` extra, `pip install "scrimmage[mcp]"`; without it the command says how to install it and exits 2.
Your coding agent's client starts it and speaks MCP to it over stdio, and nothing listens on a socket.
Each tool call runs the matching `scrimmage` command as a child process and returns its one JSON document.
The paths a tool call names are confined to the root, but your agent's own files and calls are not: the agent runs with your permissions, as under `scrimmage test`.
`test` and `record` can run your agent, so they spend money when it calls a real model, and every spend counts against `--max-session-usd`.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |
| `--config CONFIG` | required | The `scrimmage.toml` every tool reads, relative to the root. It must be inside the root. It may not exist yet, so `init` can write it. |
| `--root ROOT` | the working folder | The project folder. It may not be `/`. |
| `--max-session-usd MAX_SESSION_USD` | `10` | The most this server's calls may spend in all, in dollars, a number above 0. |
| `--allow-no-budget` | off | Run `test` and `record` on a file with `max_cost_usd = "none"`. The call's own `max_cost_usd` is then the only cap. |
| `--allow-probe` | off | Let `init` take a `probe`, which runs a function of your code. |
| `--call-timeout CALL_TIMEOUT` | `1800` | Stop a command that runs longer than this, in seconds, a number above 0. |

## Arguments

None.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The client closed the connection. |
| 1 | An error escaped the server's loop, such as a failed task. Every child gets SIGTERM first, and the message is on standard error. |
| 2 | A mistake on the command line, such as a missing `--config`, a `--config` outside the root, a number that is not above 0, or the `mcp` extra not installed. |
| 128 + n | The server got signal `n`: 143 for SIGTERM, 129 for SIGHUP, 130 for SIGINT. Every child gets SIGTERM first. |

The 128 + n codes apply once the server has started; a signal during its first seconds, while it still imports, ends it with the signal's default result.

The server runs until the client closes the connection.

## Examples

### Add it to Claude Code

```text
$ claude mcp add scrimmage --scope project -- .venv/bin/scrimmage-mcp --config scrimmage.toml
```

### Leave out the required option

```text
$ scrimmage-mcp
usage: scrimmage-mcp [-h] --config CONFIG [--root ROOT]
                     [--max-session-usd MAX_SESSION_USD] [--allow-no-budget]
                     [--allow-probe] [--call-timeout CALL_TIMEOUT]
scrimmage-mcp: error: the following arguments are required: --config
$ echo $?
2
```

### Give a number that is not above 0

```text
$ scrimmage-mcp --config scrimmage.toml --max-session-usd 0
...
scrimmage-mcp: error: argument --max-session-usd: expected a number above 0, got '0'
```

## Files and network

It reads and writes whatever the five commands do, inside the root, and nothing outside it.
It listens on no socket and makes no connection of its own.
See [Security](../../security.md) for every connection.

## See also

- [Driving Scrimmage from a coding agent](../../mcp-server.md) explains the tools and what a client can ask.
- [scrimmage test](scrimmage-test.md) is the command behind the `test` tool.
- [The budget](../../budget.md) explains `max_cost_usd`.
