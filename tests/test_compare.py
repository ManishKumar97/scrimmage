"""Tests of compare.py."""

from typing import Any

import pytest

from scrimmage.compare import args_match, values_equal


@pytest.mark.parametrize(
    ("actual", "wanted", "same"),
    [
        (5, 5.0, True),
        (True, True, True),
        (1, True, False),
        (False, 0, False),
        ([1, {"paid": True}], [1, {"paid": True}], True),
        ([1, {"paid": 1}], [1, {"paid": True}], False),
        ([1, 2], [1], False),
        ({"a": 1, "b": 2}, {"a": 1}, False),
        ({"a": None}, {"b": None}, False),
        ("1", 1, False),
    ],
)
def test_1_and_true_are_not_the_same(actual: Any, wanted: Any, same: bool) -> None:
    assert values_equal(actual, wanted) is same


def test_a_call_may_have_more_arguments_than_wanted() -> None:
    assert args_match({"card": "A", "euros": 5}, {"card": "A"})
    assert not args_match({"card": "A"}, {"card": "A", "euros": 5})
    assert not args_match({"urgent": 1}, {"urgent": True})
