# scrimmage schema

`scrimmage schema` prints the JSON Schema of `scrimmage.toml` that ships with your installed Scrimmage.

## Usage

```text
usage: scrimmage schema [-h]
```

## Description

It prints the schema to standard output and exits 0.
An editor uses it to check the file as you type; see [Checking the file in your editor](../../configuration.md#checking-the-file-in-your-editor).
The schema checks the shape of the file: keys, types, label forms and fault words.
[`scrimmage check`](scrimmage-check.md) decides, because it also reads the whole file, the folder and the machine.
It reads no file of yours, makes no model call and no connection, and costs $0.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |

## Arguments

None.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The schema was printed. |

## Examples

### Save the schema for your editor

```text
$ scrimmage schema > scrimmage.schema.json
$ head -4 scrimmage.schema.json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "urn:scrimmage:schema:scrimmage-toml:v1",
  "title": "scrimmage.toml, version 1",
```

## Files and network

It reads the schema file inside the installed package and writes it to standard output.
It writes no file and makes no connection.
See [Security](../../security.md) for the connections Scrimmage makes.

## See also

- [Configuration](../../configuration.md) explains each key.
- [Schemas](../../schemas.md) lists the schemas Scrimmage ships.
- [scrimmage check](scrimmage-check.md) decides whether a file is valid.
