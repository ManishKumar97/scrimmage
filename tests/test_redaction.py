"""Tests of redaction.py."""

from scrimmage.config import Mock
from scrimmage.redaction import find_secrets, redact, redact_text
from scrimmage.tool_calls import ToolCall, ToolKind


def test_a_secret_is_found_by_the_name_of_its_variable() -> None:
    assert find_secrets(
        {
            "OPENAI_API_KEY": "sk-1234567890",
            "db_password": "correct horse",
            "HOME": "/home/ada-lovelace",
            "TOKENIZERS_PARALLELISM": "true",  # too short, it would be hidden everywhere
            "REDIS_URL": "redis://:redis-1234@localhost",
            "DOCS_URL": "https://example.com:8080/a@b",
        }
    ) == {
        "sk-1234567890": "OPENAI_API_KEY",
        "correct horse": "db_password",
        "redis-1234": "REDIS_URL",
    }


def test_the_longest_secret_is_hidden_first() -> None:
    secrets = {"abcdefgh": "SHORT_KEY", "abcdefgh-ijkl": "LONG_KEY"}
    assert redact_text("abcdefgh-ijkl abcdefgh", secrets) == "<LONG_KEY> <SHORT_KEY>"


def test_everything_else_stays_the_same() -> None:
    secrets = {"12345678": "A_KEY"}
    call = ToolCall("a:b", ToolKind.MOCK, {"n": 12345678, "list": ["12345678", None, True]})
    hidden = redact(call, secrets)
    assert hidden == ToolCall(
        "a:b", ToolKind.MOCK, {"n": 12345678, "list": ["<A_KEY>", None, True]}
    )
    assert hidden.kind is ToolKind.MOCK
    assert redact(Mock("a:b", args={}, returns="12345678"), secrets).returns == "<A_KEY>"
