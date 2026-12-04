# scrimmage prices update

`scrimmage prices update` fetches the newest `prices.toml` and saves it beside your test file, so the budget uses current model prices.

## Usage

```text
usage: scrimmage prices update [-h] [path]
```

## Description

It fetches `prices.toml` from the repository's `main` branch over HTTPS, and checks it against the schema before it writes anything.
It prints what changed from your last copy, or from the shipped prices if there is none, grouped by provider with the dates of the old and the new section.
It then saves the file as `scrimmage-runs/prices.toml` beside your test file, in a folder made with mode `0700` and a `.gitignore`.
It is the only command that reads from the network on its own, and it runs only when you type it.
It makes no model call and spends nothing.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |

## Arguments

| Argument | Default | Description |
|---|---|---|
| `path` | `scrimmage.toml` in the current folder | The test file whose folder gets `scrimmage-runs/prices.toml`. The file is not read. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The file was fetched, checked and written. |
| 2 | The fetched file fails its checks. Nothing is written. |
| 3 | The fetch failed. Nothing is written. |

## Examples

### Update the prices

```text
$ scrimmage prices update
compared with the shipped prices.toml
openai: as of 2026-12-01, the new file is as of 2026-12-01
  no price changed
anthropic: as of 2026-11-25, the new file is as of 2026-11-25
  no price changed
wrote scrimmage-runs/prices.toml
```

When a rate changed, the group lists each model added or removed, and each changed rate from old to new.

### Check which prices a file uses

```text
$ scrimmage check
scrimmage check: scrimmage.toml is valid: 1 test, 2 rows, 6 runs, 3 tools, a budget of $5, OpenAI prices as of 2026-12-01, Anthropic prices as of 2026-11-25
prices: scrimmage-runs/prices.toml, OpenAI prices as of 2026-12-01 (36 models)
prices: scrimmage-runs/prices.toml, Anthropic prices as of 2026-11-25 (18 models)
prices: the shipped prices.toml, OpenAI prices as of 2026-12-01 (36 models)
prices: the shipped prices.toml, Anthropic prices as of 2026-11-25 (18 models)
```

## Files and network

It writes `scrimmage-runs/prices.toml` beside the test file, and reads your last copy of that file.
It makes one HTTPS request, to `raw.githubusercontent.com`, and reads at most 1 MB.
Nothing else in Scrimmage connects out on its own; see [Security](../../security.md).

## See also

- [Prices](../../prices.md) explains where prices come from and how to set your own.
- [The budget](../../budget.md) explains how prices become a cost cap.
- [scrimmage check](scrimmage-check.md) prints the date of the prices a file uses.
