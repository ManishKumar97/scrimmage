# scrimmage check

Check `scrimmage.toml` for mistakes without running any tests.
It does not start your agent or call a model.

## Usage

```text
usage: scrimmage check [-h] [path]
```

## Options

| Option | Description |
| --- | --- |
| `path` | The test file. The default is `scrimmage.toml` in the current folder. |
| `-h`, `--help` | Show help. |

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | The file is valid. |
| 2 | The file has a mistake or cannot be read. |

## Examples

### A valid file

```text
$ scrimmage check
scrimmage.toml is valid

  tests    3
```

### Mistakes in the file

Every mistake is listed at once.

```text
$ scrimmage check
scrimmage: [agent] functon is not a setting. Did you mean function?
scrimmage: [agent] function is required
scrimmage: [[test]] 'order-status' expect answer: needs at least 1

mistakes found: 3
```

## What it checks

`scrimmage check` checks the file, not your code.
