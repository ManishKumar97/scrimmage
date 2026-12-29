"""Checks scrimmage.toml against its JSON Schema and lists every mistake at once.

The schema, scrimmage-toml.v1.json, is the only place that says which keys and values exist.
This module knows the schema's own rules, such as required and pattern, and no key by name.
"""

import datetime
import difflib
import functools
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from scrimmage.errors import docs_url

SCHEMA = Path(__file__).parent / "schemas" / "scrimmage-toml.v1.json"
Schema = dict[str, Any]
TYPES = {"string": str, "integer": int, "array": list, "object": dict}


@functools.cache
def load_schema() -> Schema:
    return cast(Schema, json.loads(SCHEMA.read_text(encoding="utf-8")))


def validate_file(data: dict[str, object]) -> list[str]:
    """Return every mistake in the parsed file."""
    return [*find_dates(data, ""), *find_mistakes(data, load_schema(), "")]


def find_mistakes(value: object, schema: Schema, where: str) -> list[str]:
    """Return what is wrong with the value, by every rule of the schema."""
    if isinstance(value, datetime.date | datetime.time):
        return []  # find_dates reports it
    found: list[str] = []
    if "type" in schema and not is_type(value, schema["type"]):
        found = [f"{where}: expected {schema['type']}, got {show_value(value)}"]
    else:  # the other rules mean nothing for a value of the wrong type
        for rule, wanted in schema.items():
            if rule in RULES:
                check = RULES[rule]
                found += check(value, wanted, schema, where)
    if found and "errorMessage" in schema:
        message = f"{where}: {schema['errorMessage']}"
        # A whole table would be too much to show.
        is_table = isinstance(value, dict | list)
        return [message if is_table else f"{message}, got {show_value(value)}"]
    return found


# Names for the message


def name_key(where: str, key: str) -> str:
    """Name a key, such as [agent] runs."""
    if where:
        return f"{where} {key}"
    return {"agent": "[agent]", "test": "[[test]]"}.get(key, key)


def name_item(where: str, index: int, item: object) -> str:
    """Name one item of a list. A test is named by its name, such as [[test]] 'order-status'."""
    if where == "[[test]]" and isinstance(item, dict):
        name = cast(dict[str, object], item).get("name")
        return f"{where} {name!r}" if isinstance(name, str) else f"{where} {index}"
    return f"{where} {index}"


def show_value(value: object) -> str:
    """The wrong value for a message. A long one is left out."""
    text = repr(value)
    return text if len(text) <= 80 else f"a value of {len(text)} characters"


# Types


def is_type(value: object, wanted: str | list[str]) -> bool:
    if isinstance(wanted, list):  # any of these types will do
        return any(is_type(value, one) for one in wanted)
    if isinstance(value, bool):  # Python counts True as the number 1
        return False
    return isinstance(value, TYPES[wanted])


def find_dates(value: object, where: str) -> list[str]:
    """Refuse a TOML date or time. The agent gets its settings as JSON, which has no dates."""
    if isinstance(value, datetime.date | datetime.time):
        return [f'{where}: dates and times must be text. Write "{value}", with the quotes']
    if isinstance(value, dict):
        table = cast(dict[str, object], value)
        return [m for key, item in table.items() for m in find_dates(item, name_key(where, key))]
    if isinstance(value, list):
        items = enumerate(cast(list[object], value), 1)
        return [m for i, item in items for m in find_dates(item, name_item(where, i, item))]
    return []


# One function for each rule that the schema uses, named after the rule. Each takes the value,
# what the rule wants, the schema around the rule, and the place. A rule that is about text
# says nothing about a number, and so on, as JSON Schema has it.


def check_ref(value: object, wanted: str, schema: Schema, where: str) -> list[str]:
    name = wanted.removeprefix("#/$defs/")
    return find_mistakes(value, load_schema()["$defs"][name], where)


def check_required(value: object, wanted: list[str], schema: Schema, where: str) -> list[str]:
    if not isinstance(value, dict):
        return []
    return [f"{name_key(where, key)} is required" for key in wanted if key not in value]


def check_properties(value: object, wanted: Schema, schema: Schema, where: str) -> list[str]:
    if not isinstance(value, dict):
        return []
    table = cast(dict[str, object], value)
    return [
        mistake
        for key, item in table.items()
        if key in wanted
        for mistake in find_mistakes(item, wanted[key], name_key(where, key))
    ]


def check_additional_properties(
    value: object, wanted: bool, schema: Schema, where: str
) -> list[str]:
    """Our schema always says false here, so a key that properties does not name is a mistake."""
    if not isinstance(value, dict):
        return []
    known = list(schema["properties"])
    return [
        unknown_key_message(key, known, where)
        for key in cast(dict[str, object], value)
        if key not in known
    ]


def unknown_key_message(key: str, known: list[str], where: str) -> str:
    close = difflib.get_close_matches(key, known, n=1)
    hint = f"Did you mean {close[0]}?" if close else f"See {docs_url('configuration')}"
    return f"{name_key(where, key)} is not a setting. {hint}"


def check_items(value: object, wanted: Schema, schema: Schema, where: str) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        mistake
        for i, item in enumerate(cast(list[object], value), 1)
        for mistake in find_mistakes(item, wanted, name_item(where, i, item))
    ]


def check_min_items(value: object, wanted: int, schema: Schema, where: str) -> list[str]:
    if not isinstance(value, list) or len(cast(list[object], value)) >= wanted:
        return []
    return [f"{where}: needs at least {wanted}"]


def check_pattern(value: object, wanted: str, schema: Schema, where: str) -> list[str]:
    if not isinstance(value, str) or re.search(wanted, value):
        return []
    return [f"{where}: {show_value(value)} is not written the right way"]


def check_minimum(value: object, wanted: int, schema: Schema, where: str) -> list[str]:
    if not isinstance(value, int) or value >= wanted:
        return []
    return [f"{where}: must be at least {wanted}, got {value}"]


def check_enum(value: object, wanted: list[str], schema: Schema, where: str) -> list[str]:
    return [] if value in wanted else [f"{where}: must be one of {', '.join(wanted)}"]


# The function for each rule. find_mistakes looks a rule up here by its name in the schema.
RULES: dict[str, Callable[[object, Any, Schema, str], list[str]]] = {
    "$ref": check_ref,
    "required": check_required,
    "properties": check_properties,
    "additionalProperties": check_additional_properties,
    "items": check_items,
    "minItems": check_min_items,
    "pattern": check_pattern,
    "minimum": check_minimum,
    "enum": check_enum,
}
