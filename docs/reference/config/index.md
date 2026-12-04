# The scrimmage.toml file

One `scrimmage.toml` describes one agent and its tests.
Scrimmage names the table and key of every bad value, such as `[agent] run_timeout: expected a number of seconds, got 'abc'`.
Anything this version does not support is rejected as unknown, with exit code 2.
Nothing is ever silently ignored.

## The file's layout

| Table | What it holds | Page |
|---|---|---|
| `[agent]` | What to run, what it may call for real, and what a test may spend. One per file. | [The agent table](agent.md) |
| `[[test]]` | One question and the rules that judge its answer. At least one. | [The test table](test.md) |
| `[[test.mock]]` | A reply a test gives in place of a call. | [The mock table](mock.md) |
| `[[test.fault]]` | A failure a test makes a call have. | [The fault table](fault.md) |

Placeholders and the keys of a service are on [Placeholders and service settings](placeholders.md).
Every value of `do` is on [Faults](../faults.md), every label on [Labels](../labels.md).

## Checking the file in your editor

Scrimmage ships a JSON Schema of this file, and `scrimmage schema` prints the one that matches your installed version:

```bash
scrimmage schema > scrimmage.schema.json
```

Then make this the first line of `scrimmage.toml`:

```
#:schema ./scrimmage.schema.json
```

Taplo, the TOML language server behind VS Code's Even Better TOML extension, reads that comment and checks each key, type, label, schedule and fault word as you type.
Rust and Python teams use it the same way for `Cargo.toml` and `pyproject.toml`.
Scrimmage reads the line as a comment, so it changes nothing.
The schema checks the shape of the file only.
It cannot check what needs the whole file, your folder or your machine: a tool name against `tools`, a mock on a model call, a `type` outside your packages, a program on your `PATH`, or a test name used twice.
It cannot see your environment, so it cannot tell a `${NAME}` that is not set; Scrimmage stops on it.
It cannot tell a whole number written as `2.0` from `2`, as JSON Schema counts both as an integer, so Taplo and other editors accept `runs = 2.0`; Scrimmage rejects it.
An editor that finds nothing wrong is a good sign. `scrimmage check` decides; see [Commands](../cli/scrimmage-check.md).

## Values from the environment

`${NAME}` in any text value of the file is filled in from the environment when the file is read.
`NAME` is a letter or `_`, then letters, digits or `_`.
A name that is not set stops the test with exit 2, naming the table, the key and the name, such as `[agent] headers Authorization: ${TEST_TOKEN} is not set in the environment`.
A name set to an empty value is read as empty.
`$${` is a literal `${`, the escape Docker Compose uses too.
Unlike Compose, `$$` alone is not an escape: it stays two dollar signs, so `$$${HOME}` is a `$` and then a literal `${HOME}`.
This is the form `scrimmage record` writes for a recorded `$${`, so it reads back as it was.
Keys are never read.
In `command` the line is split into arguments first, and each argument is filled in after, so a value with a space stays one argument.
Each filled-in value of 8 characters or more is removed from every record, side-folder item, summary, report and `result.json`, as written, JSON-escaped, URL-encoded and in base64.
A value under 8 characters is not removed, as it would match too much other text: keep secrets longer than that.
A row's hash in `result.json` is taken over the file as written, `${NAME}` and all, so it never covers a value from the environment, and a rotated token is not a changed test.

## Coming in later versions

These are part of Scrimmage's design but not of this version.
Using one now stops the test: it is rejected as unknown.

- Settings: `records`.
- Labels: `auth:`, and model providers other than OpenAI and Anthropic.
- Faults: `append` on a model call, and `status` on a tool.
