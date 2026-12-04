# Exit codes

The `scrimmage` commands exit with 0, 1, 2 or 3.
Code 1 is used by `test` and `record` only.

| Code | Name | Meaning |
|---|---|---|
| 0 | ok | The command did its job. |
| 1 | row failed | `test`: a row failed a rule. `record`: the file is written, and a call is listed by hand or a run did not answer. |
| 2 | mistake | Something you can fix: the file, a flag, a path, or a call the test does not allow. For `test` that includes a refused call, a fault that never fired, a mock that does not fit its type, a misspelled label, a failed baseline, a row with no result, or a test the budget stopped. |
| 3 | infrastructure | An infrastructure error outside your test: a run whose record is incomplete, an error from the provider nobody injected, or a failure inside Scrimmage itself. |

Examples of code 3 are `scrimmage check --service` finding a service that is not gated, `scrimmage prices update` failing to fetch, and `scrimmage test` meeting a library version it cannot gate.

## By command

Each command's own page has the full list of causes.

| Command | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| [`scrimmage test`](cli/scrimmage-test.md#exit-codes) | Every row passed. | A row failed a rule. | A mistake in the test, a row with no result, or a test the budget stopped. | An infrastructure error, or a stop with Ctrl-C or SIGTERM. |
| [`scrimmage check`](cli/scrimmage-check.md#exit-codes) | The file is valid. | | A mistake in the file, or a file that cannot be read. | Scrimmage itself failed while reading the file. |
| [`scrimmage record`](cli/scrimmage-record.md#exit-codes) | Every call that needs a mock got one, and every run answered. | The file is written, and a call is listed by hand, or a run did not answer. | A mistake, or a stop on the budget, which writes nothing. | An infrastructure error. |
| [`scrimmage init`](cli/scrimmage-init.md#exit-codes) | A draft or the example was written. | | No entry point was found, or the target exists. | Scrimmage's own failure. |
| [`scrimmage show`](cli/scrimmage-show.md#exit-codes) | Something was shown. | | No such folder or run, a bad run id, a folder with no run records, an unread version, or a file `show` refuses to open. | Scrimmage's own failure. |
| [`scrimmage prices update`](cli/scrimmage-prices-update.md#exit-codes) | The file was fetched, checked and written. | | The fetched file fails its checks. | The fetch failed. |
| [`scrimmage cert`](cli/scrimmage-cert.md#exit-codes) | The three files were written. | | A name, an address or a folder that cannot be used. | |
| [`scrimmage schema`](cli/scrimmage-schema.md#exit-codes) | The schema was printed. | | | |
| [`scrimmage path`](cli/scrimmage-path.md#exit-codes) | The path was printed. | | The folder is not a real folder on disk. | |

`scrimmage` with no command prints the usage and exits 2.
See [Commands](cli/index.md).

## The two other commands

| Command | Codes |
|---|---|
| [`scrimmage-run`](cli/scrimmage-run.md#exit-codes) | 0 for `--help`, 2 for no command, 126 when the command cannot be run, 127 when it is not found, and otherwise the command's own code. |
| [`scrimmage-mcp`](cli/scrimmage-mcp.md#exit-codes) | 0 when the client closed the connection, 1 for an error that escaped the server's loop, 2 for a mistake on the command line, and 128 + n for signal n. |

## In JSON

With `--json`, the document's `exit` is the process's exit code, and its `status` is a word for it.
See [JSON output](json/result.md#the-envelope) for the words.
