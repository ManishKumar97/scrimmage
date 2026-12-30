"""Tests of tool_calls.py for the calls that are easy to get wrong."""

import asyncio

import pytest

from scrimmage.config import Mock
from scrimmage.tool_calls import (
    ToolCall,
    ToolKind,
    get_mocked_result,
    record_async_calls,
    record_calls,
)


def add_to_cart(cart: list[str], item: str = "book") -> list[str]:
    cart.append(item)
    return cart


def test_a_call_is_recorded_as_it_was_made() -> None:
    """The tool changes the list, but the record must still show it empty."""
    calls: list[ToolCall] = []
    recorded = record_calls(add_to_cart, "shop:add_to_cart", calls, None, None)
    cart: list[str] = []
    assert recorded(cart) is cart  # the agent gets the very same object as without Scrimmage
    cart.append("pen")
    [call] = calls
    assert call.args == {"cart": []}
    assert call.result == ["book"]


def test_a_call_that_does_not_fit_the_tool_is_recorded_with_its_error() -> None:
    calls: list[ToolCall] = []
    recorded = record_calls(add_to_cart, "shop:add_to_cart", calls, None, None)
    with pytest.raises(TypeError):
        recorded([], colour="red")
    [call] = calls
    assert call.args == {"colour": "red"}
    assert (call.error or "").startswith(
        "TypeError: add_to_cart() got an unexpected keyword argument"
    )


def test_an_object_is_recorded_as_text() -> None:
    calls: list[ToolCall] = []
    record_calls(repr, "builtins:repr", calls, None, None)(ValueError)
    [call] = calls
    assert call.args == {"obj": "<class 'ValueError'>"}


def test_an_async_tool_that_fails_is_recorded_with_its_error() -> None:
    async def send(text: str) -> None:
        raise ConnectionError("offline")

    calls: list[ToolCall] = []
    with pytest.raises(ConnectionError):
        asyncio.run(record_async_calls(send, "mail:send", calls, None, None)("Hi"))
    assert calls == [
        ToolCall("mail:send", ToolKind.REAL, {"text": "Hi"}, error="ConnectionError: offline")
    ]


def test_a_change_to_a_mocked_result_does_not_reach_the_next_call() -> None:
    mocks = [Mock("shop:get_cart", args={}, returns=["book"])]
    get_mocked_result(mocks, {}).append("pen")
    assert get_mocked_result(mocks, {}) == ["book"]


def test_the_function_in_place_of_the_tool_keeps_its_name() -> None:
    """Agent frameworks tell the model the name of the function."""
    assert record_calls(add_to_cart, "shop:add_to_cart", [], None, None).__name__ == "add_to_cart"


def test_a_wrong_call_fails_with_a_mock_too() -> None:
    mock = Mock("shop:add_to_cart", args={}, returns=["book"])
    recorded = record_calls(add_to_cart, "shop:add_to_cart", [], None, [mock])
    with pytest.raises(TypeError, match="missing a required argument: 'cart'"):
        recorded()
