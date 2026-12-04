# Install

Scrimmage runs on Python 3.11, 3.12, 3.13 and 3.14.
The test suite runs on all four versions, on Linux.
A newer Python installs, because the package sets no upper bound, but it is untested.
It is tested on Linux only. macOS is expected to work, but it is not in CI.

Install it in your **test environment only**, never in a production image.
It patches functions inside your agent's process while a test runs, so it belongs where you test.

## The package

| Package | Import name | What it is |
|---|---|---|
| `scrimmage` | `scrimmage` | The runner, the commands (`scrimmage`, `scrimmage-run` and `scrimmage-mcp`), and the code that runs inside your agent during a test |

It depends on nothing outside Python's standard library.
So installing it on its own never changes the versions of the libraries your agent uses.
The two extras are the exception, as the next paragraphs say.
You never type the import name: you write `scrimmage.toml` and run the commands.
`scrimmage --version` prints the installed version and the git commit it was built from, such as `scrimmage 0.1.0 (commit affa0d3effaf, clean)`.
The version is the second word.
`(commit unknown)` means the build could not name its commit, which is the case for a copy of the source with no git history.

It has two extras.
`scrimmage[mcp]` adds the Scrimmage MCP server, `scrimmage-mcp`, and the `mcp` library it needs; see [Driving Scrimmage from a coding agent](mcp-server.md).
The server is built on that library's low-level API, so the extra asks for `mcp` 2.3 and no later minor (`mcp>=2.3,<2.4`).
If your agent uses another `mcp` version, install the extra in its own environment, as the server runs as a separate command.
`scrimmage[cert]` adds the `cryptography` library that `scrimmage cert` needs, as `cryptography>=46`, with no upper bound.
If your agent uses `cryptography`, that install can raise its version.
Only `mcp` is pinned to one minor.

## From PyPI

### With pip

pip is Python's standard package installer.

```bash
python -m venv .venv
. .venv/bin/activate
pip install scrimmage
```

### With uv

uv is a fast Python package and project manager from Astral, used in place of pip and venv.

```bash
uv venv
. .venv/bin/activate
uv pip install scrimmage
```

To use a Python version other than uv's default, add it to the first command, such as `uv venv -p 3.11`.

In a project uv manages, add it to the project with `uv add --dev scrimmage`.
A later `uv sync` removes a package that is not a dependency of the project, so a plain `uv pip install` does not survive it.
To keep Scrimmage out of the project's files instead, run `uv sync --inexact`, which leaves extra packages alone.

To install an extra, put its name in brackets, such as `pip install "scrimmage[mcp]"`.

## From a clone

To run the code on the main branch, or to change it, install from the repository.

```bash
git clone https://github.com/ManishKumar97/scrimmage
cd scrimmage
pip install ./packages/scrimmage
```

With uv, the last line is `uv pip install ./packages/scrimmage`.
From your own project's folder, `uv add --dev /path/to/scrimmage/packages/scrimmage` writes a path source into your `pyproject.toml` and `uv.lock`, so CI and your teammates need the clone at the same path.

### As wheel files

A wheel is Python's built package format.
Build the wheel once, then install it where the clone is not available, such as a CI image:

```bash
uv build --package scrimmage --wheel -o dist
uv pip install --no-index --find-links dist scrimmage
```

`--no-index` makes the installer look only in `dist`, so nothing of the same name is taken from PyPI.
With pip, the second command is `pip install --no-index --find-links dist scrimmage`.

## Check it worked

```bash
scrimmage --help
scrimmage-run python -c "print('ok')"
python -c "import scrimmage"
```

The first prints the commands, the second prints `ok`, and the last prints nothing.
`scrimmage-run` with no test running changes nothing in the program it starts.
See [Commands](reference/cli/index.md).

Your agent also needs its own libraries in the same environment, such as `openai`.
Then try the [Quickstart](quickstart.md).
