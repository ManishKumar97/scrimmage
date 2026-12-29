# Install Scrimmage

Scrimmage tests AI agents before they are released to production.
Install it in your development or test environment.

## Requirements

- Python 3.11 or later
- Linux or macOS

## Install

With pip:

```bash
python -m venv .venv
. .venv/bin/activate
pip install scrimmage
```

On Debian and Ubuntu, run `sudo apt install python3-venv` first.

With uv, in your project:

```bash
uv add --dev scrimmage
```

## Verify

```bash
scrimmage --version
```

## Extras

| Extra | Adds |
|---|---|
| `scrimmage[mcp]` | The [MCP server](mcp-server.md) for coding agents |
| `scrimmage[cert]` | The [`scrimmage cert`](reference/cli/scrimmage-cert.md) command |

For example, `pip install "scrimmage[mcp]"`.

## Next step

Follow the [Quickstart](quickstart.md).
