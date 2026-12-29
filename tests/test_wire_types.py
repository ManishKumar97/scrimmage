"""Fields and Reply hide a parsed request or reply from every module that is not a provider."""

import ast
import copy
import pickle
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import scrimmage
from scrimmage import provider_anthropic, provider_openai
from scrimmage.providers.base import NO_FIELDS, Fields, Reply
from scrimmage.providers.impl import wire

SRC = Path(scrimmage.__file__).parent
CONTENT: dict[str, object] = {"model": "m", "messages": [{"content": "sk-secret-text"}]}
BOTH_TYPES = pytest.mark.parametrize("wire_type", [Fields, Reply])


@BOTH_TYPES
def test_the_content_cannot_be_read_as_a_dict(wire_type: type) -> None:
    held: Any = wire_type(CONTENT)
    assert not isinstance(held, dict)
    assert held != CONTENT
    for name in ("get", "items", "keys", "values", "pop", "setdefault", "copy", "__dict__"):
        assert not hasattr(held, name), name
    uses: list[Callable[[], object]] = [
        lambda: len(held),
        lambda: list(held),
        lambda: held["model"],
        lambda: "model" in held,
    ]
    for use in uses:
        with pytest.raises(TypeError):
            use()


@BOTH_TYPES
def test_the_content_is_never_printed(wire_type: type) -> None:
    held = wire_type(CONTENT)
    shown = f"{wire_type.__name__}(...)"
    assert [repr(held), str(held), f"{held}"] == [shown] * 3


@BOTH_TYPES
def test_the_content_cannot_be_copied_out(wire_type: type) -> None:
    held: Any = wire_type(CONTENT)
    uses: list[Callable[[], object]] = [
        lambda: pickle.dumps(held),
        lambda: pickle.dumps(held, protocol=0),
        lambda: copy.copy(held),
        lambda: copy.deepcopy(held),
        lambda: held.__reduce__(),
        lambda: held.__getstate__(),
    ]
    for use in uses:
        with pytest.raises(TypeError, match="opaque"):
            use()


@BOTH_TYPES
def test_the_class_has_one_slot_and_is_final(wire_type: Any) -> None:
    assert wire_type.__slots__ == ("_wire_value",)
    assert wire_type.__final__


def test_a_provider_can_open_what_was_wrapped() -> None:
    assert wire.fields_dict(wire.wrap_fields(CONTENT)) == CONTENT
    assert wire.fields_dict(NO_FIELDS) == {}
    assert wire.fields_dict(None) == {}
    assert wire.reply_value(Reply([1, 2])) == [1, 2]


@BOTH_TYPES
@pytest.mark.parametrize("provider", [provider_openai, provider_anthropic])
def test_a_provider_that_forgets_to_open_a_request_gets_an_error(
    provider: Any, wire_type: type
) -> None:
    """Without the error, the request would read as an empty one."""
    with pytest.raises(TypeError, match="opaque"):
        provider._obj(wire_type(CONTENT))
    assert provider._obj(CONTENT) == CONTENT
    assert provider._obj(None) == {}


def test_the_type_checker_reports_every_module_that_opens_a_request() -> None:
    """Standard mode allows the use of private names unless the first line forbids it."""
    first_lines = {path: path.read_text().split("\n")[0] for path in SRC.rglob("*.py")}
    standard = {path: line for path, line in first_lines.items() if "pyright: standard" in line}
    assert SRC / "http_gate.py" in standard
    assert [path for path, line in standard.items() if "reportPrivateUsage=true" not in line] == []


def test_the_file_that_may_open_a_request_holds_only_three_functions() -> None:
    """The type checker allows private names in the whole of wire.py."""
    body = ast.parse(Path(wire.__file__).read_text()).body
    code = [node for node in body if not isinstance(node, ast.Expr | ast.ImportFrom)]
    names = [node.name if isinstance(node, ast.FunctionDef) else ast.unparse(node) for node in code]
    assert names == ["fields_dict", "wrap_fields", "reply_value"]
