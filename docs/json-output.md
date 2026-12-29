# JSON output

`scrimmage test --json`, `scrimmage check --json`, `scrimmage record --json`, `scrimmage init --json` and `scrimmage show --json` print one JSON document on standard output and nothing else.
They are for a coding agent or a CI step that reads the result, not the table.
A mistake in the command line itself, such as an unknown flag, is printed as text on standard error, with exit 2.
Its fields are on these pages:

| Page | What it lists |
|---|---|
| [JSON output: the result](reference/json/result.md) | The envelope every document starts with, the `test` document and `--compare`. |
| [JSON output: the other commands](reference/json/commands.md) | The `check`, `record`, `init` and `show` documents. |
| [JSON output: records and values](reference/json/records.md) | The lines of a run's record, and the values a field may take. |

Its shape is the JSON Schema `cli.v1.json`; see [Schemas](schemas.md).
