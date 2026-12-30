"""Tests of validate.py for what the files in config_cases.py do not show."""

import tomllib

import jsonschema

import config_cases
from scrimmage import validate


def test_an_unknown_key_with_no_similar_key_gets_no_hint() -> None:
    file = tomllib.loads(config_cases.GOOD + "[zzz]\n")
    assert validate.validate_file(file) == ["zzz: unknown"]


def test_a_long_value_is_left_out_of_the_message() -> None:
    file = tomllib.loads(config_cases.GOOD)
    file["agent"]["function"] = "x" * 200
    assert validate.validate_file(file) == [
        "[agent] function: expected a path such as shop.agent:answer, got 202 characters"
    ]


def test_the_official_library_agrees() -> None:
    """validate.py is our own, so jsonschema must accept and refuse the same files."""
    library = jsonschema.Draft202012Validator(validate.load_schema())
    for text in (config_cases.GOOD, *(text for text, _ in config_cases.BAD.values())):
        file = tomllib.loads(text)
        assert library.is_valid(file) == (validate.validate_file(file) == []), text
