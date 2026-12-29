"""Tests of validate.py, which checks scrimmage.toml against its JSON Schema."""

import copy
import datetime
import random
import tomllib
from collections.abc import Iterator
from typing import Any

import jsonschema
import pytest

import config_cases
from conftest import EXAMPLE
from scrimmage import validate
from scrimmage.validate import find_mistakes

GOOD_FILES = [tomllib.loads(text) for text in config_cases.GOOD.values()]
GOOD_FILES.append(tomllib.loads((EXAMPLE / "scrimmage.toml").read_text()))
LIBRARY = jsonschema.Draft202012Validator(validate.load_schema())

# What a random change puts into a good file
NEW_KEYS = [
    "call", "do", "when", "text", "find", "expect", "forbid", "model", "form", "tool", "raises",
    "returns", "json", "service", "body", "start", "runs", "as_error", "retry_after", "nope",
]  # fmt: skip
NEW_VALUES = [
    0, 1, -1, 2.5, True, "", " ", "x", [], ["x"], {}, {"a": 1}, "tool:a", "model", "always",
    "none", "timeout", "replace", "status 429", "slow 2s",
]  # fmt: skip


def places(value: Any) -> Iterator[tuple[Any, Any]]:
    """Every table and list inside the value, each with one of its keys or indexes."""
    if isinstance(value, dict | list):
        for key in value if isinstance(value, dict) else range(len(value)):
            yield value, key
            yield from places(value[key])


def randomly_changed(file: dict[str, Any], rng: random.Random) -> dict[str, Any]:
    changed = copy.deepcopy(file)
    table, key = rng.choice(list(places(changed)))
    new_value = copy.deepcopy(rng.choice(NEW_VALUES))
    change = rng.choice(["remove", "replace", "add"])
    if change == "remove":
        del table[key]
    elif change == "add" and isinstance(table, dict):
        table[rng.choice(NEW_KEYS)] = new_value
    else:
        table[key] = new_value
    return changed


# Each rule of JSON Schema


@pytest.mark.parametrize(
    ("wanted", "good", "bad", "message"),
    [
        ("string", "a", 1, "expected string, got 1"),
        ("integer", 2, 2.0, "expected integer, got 2.0"),
        ("integer", 2, True, "expected integer, got True"),
        ("number", 2.5, float("nan"), "expected number, got nan"),
        ("number", 2, float("inf"), "expected number, got inf"),
        ("boolean", False, 0, "expected boolean, got 0"),
        ("array", [], {}, "expected array, got {}"),
        ("object", {}, [], "expected object, got []"),
    ],
)
def test_type(wanted: str | list[str], good: object, bad: object, message: str) -> None:
    assert find_mistakes(good, {"type": wanted}, "key") == []
    assert find_mistakes(bad, {"type": wanted}, "key") == [f"key: {message}"]


def test_ref_follows_a_named_part_of_the_schema() -> None:
    schema = {"$ref": "#/$defs/whole"}
    assert find_mistakes(1, schema, "runs") == []
    assert find_mistakes(0, schema, "runs") == ["runs: must be a whole number of 1 or more, got 0"]


def test_required() -> None:
    schema = {"required": ["name", "path"]}
    assert find_mistakes({"name": 1, "path": 2}, schema, "tool") == []
    assert find_mistakes({"path": 2}, schema, "tool") == ["tool name is required"]


def test_properties() -> None:
    schema = {"properties": {"runs": {"minimum": 1}}}
    assert find_mistakes({"runs": 1, "other": 0}, schema, "[agent]") == []
    assert find_mistakes({"runs": 0}, schema, "[agent]") == [
        "[agent] runs: must be at least 1, got 0"
    ]


def test_additional_properties_can_be_forbidden_or_have_a_schema() -> None:
    known = {"runs": {}}
    forbidden = {"properties": known, "additionalProperties": False}
    assert find_mistakes({"runs": 1}, forbidden, "[agent]") == []
    assert find_mistakes({"rusn": 1}, forbidden, "[agent]") == [
        "[agent] rusn is not a setting. Did you mean runs?"
    ]
    assert find_mistakes({"zzz": 1}, forbidden, "[agent]") == [
        f"[agent] zzz {config_cases.UNKNOWN}"
    ]

    text_only = {"properties": known, "additionalProperties": {"type": "string"}}
    assert find_mistakes({"runs": 1, "other": "a"}, text_only, "[agent]") == []
    assert find_mistakes({"other": 1}, text_only, "[agent]") == [
        "[agent] other: expected string, got 1"
    ]


def test_property_names() -> None:
    schema = {"propertyNames": {"maxLength": 3}}
    assert find_mistakes({"abc": 1}, schema, "headers") == []
    assert find_mistakes({"abcd": 1}, schema, "headers") == ["headers: is longer than 3 characters"]


def test_items_are_numbered_from_1() -> None:
    schema = {"items": {"type": "string"}}
    assert find_mistakes(["a", "b"], schema, "tools") == []
    assert find_mistakes(["a", 5], schema, "tools") == ["tools 2: expected string, got 5"]


def test_min_items() -> None:
    assert find_mistakes(["a"], {"minItems": 1}, "expect") == []
    assert find_mistakes([], {"minItems": 1}, "expect") == ["expect: needs at least 1"]


def test_pattern_reads_to_the_very_end_of_the_text() -> None:
    schema = {"pattern": "^(first|last)$"}
    assert find_mistakes("first", schema, "when") == []
    for bad in ("firs", "first\n"):
        assert find_mistakes(bad, schema, "when") == [f"when: {bad!r} is not written the right way"]


def test_min_length_and_max_length() -> None:
    schema = {"minLength": 1, "maxLength": 3}
    assert find_mistakes("a", schema, "text") == find_mistakes("abc", schema, "text") == []
    assert find_mistakes("", schema, "text") == ["text: cannot be empty"]
    assert find_mistakes("abcd", schema, "text") == ["text: is longer than 3 characters"]


def test_minimum_maximum_and_exclusive_minimum() -> None:
    limits = {"minimum": 1, "maximum": 3}
    assert find_mistakes(1, limits, "runs") == find_mistakes(3, limits, "runs") == []
    assert find_mistakes(0, limits, "runs") == ["runs: must be at least 1, got 0"]
    assert find_mistakes(4, limits, "runs") == ["runs: must be at most 3, got 4"]
    assert find_mistakes(0.1, {"exclusiveMinimum": 0}, "dollars") == []
    assert find_mistakes(0, {"exclusiveMinimum": 0}, "dollars") == [
        "dollars: must be above 0, got 0"
    ]


def test_enum() -> None:
    schema = {"enum": ["openai", "anthropic"]}
    assert find_mistakes("openai", schema, "provider") == []
    assert find_mistakes("gemini", schema, "provider") == [
        "provider: must be one of openai, anthropic, got 'gemini'"
    ]
    assert find_mistakes("opnai", schema, "provider") == [
        "provider: must be one of openai, anthropic, got 'opnai'. Did you mean openai?"
    ]


def test_const() -> None:
    assert find_mistakes("none", {"const": "none"}, "budget") == []
    assert find_mistakes("off", {"const": "none"}, "budget") == ["budget: must be none, got 'off'"]


def test_all_of_lists_the_mistakes_of_every_part() -> None:
    schema = {"allOf": [{"required": ["a"]}, {"required": ["b"]}]}
    assert find_mistakes({"a": 1, "b": 1}, schema, "mock") == []
    assert find_mistakes({}, schema, "mock") == ["mock a is required", "mock b is required"]


def test_any_of_explains_the_part_that_takes_this_type() -> None:
    schema = {"anyOf": [{"type": "string", "minLength": 1}, {"$ref": "#/$defs/whole"}]}
    assert find_mistakes("a", schema, "key") == find_mistakes(1, schema, "key") == []
    assert find_mistakes("", schema, "key") == ["key: cannot be empty"]
    assert find_mistakes(0, schema, "key") == ["key: must be a whole number of 1 or more, got 0"]
    assert find_mistakes([], schema, "key") == ["key: [] is not allowed here"]


def test_one_of() -> None:
    schema = {"oneOf": [{"required": ["function"]}, {"required": ["command"]}]}
    assert find_mistakes({"function": 1}, schema, "[agent]") == []
    for bad in ({}, {"function": 1, "command": 1}):
        assert find_mistakes(bad, schema, "[agent]") == ["[agent]: must fit exactly one of 2 forms"]


def test_not() -> None:
    schema = {"not": {"required": ["children"]}}
    assert find_mistakes({}, schema, "[agent]") == []
    assert find_mistakes({"children": True}, schema, "[agent]") == ["[agent]: is not allowed here"]


def test_if_then_else() -> None:
    schema = {"if": {"type": "string"}, "then": {"minLength": 1}, "else": {"minimum": 1}}
    assert find_mistakes("a", schema, "key") == find_mistakes(1, schema, "key") == []
    assert find_mistakes("", schema, "key") == ["key: cannot be empty"]
    assert find_mistakes(0, schema, "key") == ["key: must be at least 1, got 0"]
    assert find_mistakes(0, {"if": {"type": "string"}, "then": {"minLength": 1}}, "key") == []


def test_dependent_schemas_hold_only_when_the_key_is_there() -> None:
    schema = {"dependentSchemas": {"body": {"required": ["service"]}}}
    assert (
        find_mistakes({}, schema, "[agent]")
        == find_mistakes({"body": 1, "service": 1}, schema, "")
        == []
    )
    assert find_mistakes({"body": 1}, schema, "[agent]") == ["[agent] service is required"]


def test_an_error_message_replaces_what_the_rules_say() -> None:
    schema = {"type": "integer", "minimum": 1, "errorMessage": "must be 1 or more"}
    assert find_mistakes(1, schema, "runs") == []
    assert find_mistakes("a", schema, "runs") == ["runs: must be 1 or more, got 'a'"]
    # A table is too much to show.
    assert find_mistakes({"a": 1}, schema, "runs") == ["runs: must be 1 or more"]


def rules_used(schema: dict[str, Any]) -> set[str]:
    """The name of every rule in the schema and in the schemas inside it."""
    names = set(schema)
    for rule, value in schema.items():
        if rule in ("properties", "$defs", "dependentSchemas"):  # keys of the file, not rules
            inner = list(value.values())
        else:
            inner = value if isinstance(value, list) else [value]
        for part in inner:
            if isinstance(part, dict) and rule not in ("const", "enum"):
                names |= rules_used(part)
    return names


def test_no_rule_of_the_schema_is_ignored() -> None:
    notes = {"$schema", "$id", "$defs", "title", "description", "errorMessage"}
    elsewhere = {"type", "then", "else"}  # find_mistakes and check_if read these
    assert rules_used(validate.load_schema()) - set(validate.RULES) == notes | elsewhere


# The whole file


def test_all_mistakes_are_listed_in_the_order_of_the_file() -> None:
    file = tomllib.loads(config_cases.MINIMAL)
    file["agent"] |= {"runs": 0, "children": "yes", "parallel": 0}
    file["test"][0]["pass_rate"] = 2
    assert validate.validate_file(file) == [
        "[agent] runs: must be a whole number of 1 or more, got 0",
        "[agent] children: expected boolean, got 'yes'",
        "[agent] parallel: must be a whole number of 1 or more, got 0",
        "[[test]] 't' pass_rate: must be a number above 0 and up to 1, got 2",
    ]


def test_a_date_is_refused_once_wherever_it_is() -> None:
    day = datetime.date(2026, 11, 7)
    message = 'dates and times must be text. Write "2026-11-07", with the quotes'
    mock = {"call": "tool:t", "returns": [day], "recorded": day}
    assert validate.validate_part("mock", mock, "mock 1") == [
        f"mock 1 returns 1: {message}",
        f"mock 1 recorded: {message}",
    ]


def test_a_long_value_and_a_secret_are_not_shown() -> None:
    [long] = find_mistakes("x" * 200, {"type": "integer"}, "runs")
    assert long == "runs: expected integer, got a value of 202 characters"
    [huge] = find_mistakes(16**5000, {"type": "integer"}, "runs")
    assert huge == "runs: expected integer, got a number that is too long to show"

    secret = "sk-" + "a1B2" * 10
    [hidden] = find_mistakes(secret, {"type": "integer"}, "runs")
    assert hidden == "runs: expected integer, got '[secret removed]'"


def test_validate_agrees_with_the_jsonschema_library() -> None:
    """The two differ only on 2.0, on nan and inf, on dates and on a line break at the end."""
    rng = random.Random(1)
    changed = [randomly_changed(rng.choice(GOOD_FILES), rng) for _ in range(500)]
    accepted = 0
    for file in GOOD_FILES + changed:
        found = validate.validate_file(file)
        assert (found == []) == LIBRARY.is_valid(file), (file, found)
        accepted += not found
    # Both answers must come up often, or the comparison proves little.
    assert len(GOOD_FILES) + 50 < accepted < 400
