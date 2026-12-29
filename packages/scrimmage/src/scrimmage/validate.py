"""Checks scrimmage.toml against its JSON Schema and lists every mistake at once.

The schema, scrimmage-toml.v1.json, is the only place that says which keys and values exist.
This module knows the schema's own rules, such as required and pattern, and no key by name.
"""

import datetime
import difflib
import functools
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from scrimmage.errors import docs_url
from scrimmage.redact import redact

SCHEMA = Path(__file__).parent / "schemas" / "scrimmage-toml.v1.json"
Schema = dict[str, Any]
TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": int | float,
    "boolean": bool,
    "array": list,
    "object": dict,
}


@functools.cache
def load_schema() -> Schema:
    return cast(Schema, json.loads(SCHEMA.read_text(encoding="utf-8")))


def validate_file(data: dict[str, object]) -> list[str]:
    """Return every mistake in the parsed file."""
    return [*find_dates(data, ""), *find_mistakes(data, load_schema(), "")]


def validate_part(name: str, value: object, where: str) -> list[str]:
    """Return every mistake in one part of the file, such as a mock."""
    return [*find_dates(value, where), *find_mistakes(value, load_schema()["$defs"][name], where)]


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
    return list(dict.fromkeys(found))


def is_valid(value: object, schema: Schema) -> bool:
    return not find_mistakes(value, schema, "")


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
    """The wrong value for a message, with no secret in it.

    A long value is left out, not cut. Part of a secret would no longer be found and removed.
    """
    try:
        text = redact(repr(value))
    except ValueError:  # Python does not print a number of thousands of digits
        return "a number that is too long to show"
    return text if len(text) <= 80 else f"a value of {len(text)} characters"


# Types


def is_type(value: object, wanted: str | list[str]) -> bool:
    if isinstance(wanted, list):
        return any(is_type(value, name) for name in wanted)
    if isinstance(value, bool):  # Python counts True as the number 1
        return wanted == "boolean"
    if isinstance(value, int | float) and not abs(value) <= sys.float_info.max:
        return False  # infinity, nan, or a number with hundreds of digits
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
    value: object, wanted: Any, schema: Schema, where: str
) -> list[str]:
    """additionalProperties: the keys that properties does not name."""
    if not isinstance(value, dict):
        return []
    known: Schema = schema.get("properties", {})
    others = {k: v for k, v in cast(dict[str, object], value).items() if k not in known}
    if wanted is False:
        return [unknown_key_message(key, list(known), where) for key in others]
    return [
        m for key, item in others.items() for m in find_mistakes(item, wanted, name_key(where, key))
    ]


def unknown_key_message(key: str, known: list[str], where: str) -> str:
    close = difflib.get_close_matches(key, known, n=1)
    hint = f"Did you mean {close[0]}?" if close else f"See {docs_url('configuration')}"
    return f"{name_key(where, key)} is not a setting. {hint}"


def check_property_names(value: object, wanted: Schema, schema: Schema, where: str) -> list[str]:
    if not isinstance(value, dict):
        return []
    return [m for key in cast(dict[str, object], value) for m in find_mistakes(key, wanted, where)]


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


@functools.cache
def compile_pattern(pattern: str) -> re.Pattern[str]:
    # In Python $ also matches before a last line break. \Z is the real end of the text.
    return re.compile(re.sub(r"\$(?=$|\)|\|)", r"\\Z", pattern))


def check_pattern(value: object, wanted: str, schema: Schema, where: str) -> list[str]:
    if not isinstance(value, str) or compile_pattern(wanted).search(value):
        return []
    return [f"{where}: {show_value(value)} is not written the right way"]


def check_min_length(value: object, wanted: int, schema: Schema, where: str) -> list[str]:
    if not isinstance(value, str) or len(value) >= wanted:
        return []
    return [f"{where}: cannot be empty"]


def check_max_length(value: object, wanted: int, schema: Schema, where: str) -> list[str]:
    if not isinstance(value, str) or len(value) <= wanted:
        return []
    return [f"{where}: is longer than {wanted} characters"]


def make_number_check(
    holds: Callable[[float, float], bool], words: str
) -> Callable[[object, float, Schema, str], list[str]]:
    """Make the function of a rule that compares a number with a limit."""

    def check(value: object, wanted: float, schema: Schema, where: str) -> list[str]:
        if isinstance(value, bool) or not isinstance(value, int | float) or holds(value, wanted):
            return []
        return [f"{where}: must be {words} {wanted}, got {value!r}"]

    return check


def check_enum(value: object, wanted: list[object], schema: Schema, where: str) -> list[str]:
    if value in wanted:
        return []
    names = [str(word) for word in wanted]
    close = difflib.get_close_matches(str(value), names, n=1)
    hint = f". Did you mean {close[0]}?" if close else ""
    return [f"{where}: must be one of {', '.join(names)}, got {show_value(value)}{hint}"]


def check_const(value: object, wanted: object, schema: Schema, where: str) -> list[str]:
    return [] if value == wanted else [f"{where}: must be {wanted}, got {show_value(value)}"]


def check_all_of(value: object, wanted: list[Schema], schema: Schema, where: str) -> list[str]:
    return [mistake for part in wanted for mistake in find_mistakes(value, part, where)]


def check_any_of(value: object, wanted: list[Schema], schema: Schema, where: str) -> list[str]:
    found = [find_mistakes(value, part, where) for part in wanted]
    if not all(found):
        return []
    # The option for this type of value says what is wrong with it. The others only say that
    # they want another type.
    same_type = [f for f, part in zip(found, wanted, strict=True) if accepts_type(value, part)]
    return same_type[0] if same_type else [f"{where}: {show_value(value)} is not allowed here"]


def accepts_type(value: object, schema: Schema) -> bool:
    if "$ref" in schema and "type" not in schema:
        return accepts_type(value, load_schema()["$defs"][schema["$ref"].removeprefix("#/$defs/")])
    return is_type(value, schema["type"]) if "type" in schema else False


def check_one_of(value: object, wanted: list[Schema], schema: Schema, where: str) -> list[str]:
    if sum(is_valid(value, part) for part in wanted) == 1:
        return []
    return [f"{where}: must fit exactly one of {len(wanted)} forms"]


def check_not(value: object, wanted: Schema, schema: Schema, where: str) -> list[str]:
    return [f"{where}: is not allowed here"] if is_valid(value, wanted) else []


def check_if(value: object, wanted: Schema, schema: Schema, where: str) -> list[str]:
    branch = "then" if is_valid(value, wanted) else "else"
    return find_mistakes(value, schema[branch], where) if branch in schema else []


def check_dependent_schemas(value: object, wanted: Schema, schema: Schema, where: str) -> list[str]:
    """dependentSchemas: the rules that hold only when a key is there."""
    if not isinstance(value, dict):
        return []
    keys = cast(dict[str, object], value)
    return [
        m for key, part in wanted.items() if key in keys for m in find_mistakes(keys, part, where)
    ]


RULES: dict[str, Callable[[object, Any, Schema, str], list[str]]] = {
    "$ref": check_ref,
    "required": check_required,
    "properties": check_properties,
    "additionalProperties": check_additional_properties,
    "propertyNames": check_property_names,
    "items": check_items,
    "minItems": check_min_items,
    "pattern": check_pattern,
    "minLength": check_min_length,
    "maxLength": check_max_length,
    "minimum": make_number_check(lambda value, limit: value >= limit, "at least"),
    "maximum": make_number_check(lambda value, limit: value <= limit, "at most"),
    "exclusiveMinimum": make_number_check(lambda value, limit: value > limit, "above"),
    "enum": check_enum,
    "const": check_const,
    "allOf": check_all_of,
    "anyOf": check_any_of,
    "oneOf": check_one_of,
    "not": check_not,
    "if": check_if,
    "dependentSchemas": check_dependent_schemas,
}
