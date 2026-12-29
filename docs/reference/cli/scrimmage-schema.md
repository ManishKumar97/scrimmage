# scrimmage schema

Print the JSON Schema of `scrimmage.toml`.
Code editors can use it to complete keys and mark mistakes.

## Usage

```text
usage: scrimmage schema [-h]
```

## Options

| Option | Description |
|---|---|
| `-h`, `--help` | Show help. |

## Example

Save the schema to a file:

```bash
scrimmage schema > scrimmage.schema.json
```

!!! tip
    Add this as the first line of `scrimmage.toml`, so editors that support JSON Schema can find it:

    ```toml
    #:schema ./scrimmage.schema.json
    ```

The schema covers the shape of the file, such as its keys and types.
Run [`scrimmage check`](scrimmage-check.md) to check the whole file.
