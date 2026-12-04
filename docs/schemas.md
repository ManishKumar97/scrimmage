# Schemas

Scrimmage ships JSON Schema files inside the `scrimmage` package.
JSON Schema is the standard format for describing the shape of a JSON document.
Editors, CI checks and API tools read it.

This page is built from those files each time the site is built, so it matches the code of that build.
Each section below lists the keys of every table in one schema, then gives the whole file.
You can also download each file from its section.

`scrimmage schema` prints the schema of `scrimmage.toml` that matches your installed version.
An editor can then check the file as you type; see [Checking the file in your editor](reference/config/index.md#checking-the-file-in-your-editor).

A schema checks shape only: keys, types and the form of a text.
Scrimmage itself checks more when it reads a file, so a value can fit a schema and still be refused.
For example, the schema of `scrimmage.toml` takes `replace` and `slow` on a model fault, and `replace` only with a `model`, but it cannot tell a streamed model call from one that is not: that is found when the call runs.

The schema of a run's record, `record.v1.json`, is closed: a field it does not list is an error.
`cli.v1.json` is open, so the two differ on purpose.
From 0.1.0 on, within `record.v1`, fields are only added, and a field is never renamed, removed or given another meaning; records written by the 0.1.0 release candidates can differ.
A record written by a newer Scrimmage can therefore hold a field that an older copy of the schema does not list.
Validate a record against the `record.v1.json` shipped with the Scrimmage version that wrote it, not against a copy pinned from an older version.
`scrimmage schema` prints only the schema of `scrimmage.toml`; the other files are in the installed package, under `scrimmage/schemas/`, and in the sections below.

<!-- shipped schemas -->
