"""Tests of tool_calls.py for the calls that are easy to get wrong."""

import asyncio

import pytest

from scrimmage.config import Fault, Mock
from scrimmage.tool_calls import (
    Recording,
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
    recording = Recording(agent_is_running=True)
    recorded = record_calls(add_to_cart, "shop:add_to_cart", recording, None, None)
    cart: list[str] = []
    assert recorded(cart) is cart  # the agent gets the very same object as without Scrimmage
    cart.append("pen")
    [call] = recording.calls
    assert call.args == {"cart": []}
    assert call.result == ["book"]


def test_a_call_that_does_not_fit_the_tool_is_recorded_with_its_error() -> None:
    recording = Recording(agent_is_running=True)
    recorded = record_calls(add_to_cart, "shop:add_to_cart", recording, None, None)
    with pytest.raises(TypeError):
        recorded([], colour="red")
    [call] = recording.calls
    assert call.args == {"colour": "red"}
    assert (call.error or "").startswith(
        "TypeError: add_to_cart() got an unexpected keyword argument"
    )


def test_an_object_is_recorded_as_text() -> None:
    recording = Recording(agent_is_running=True)
    record_calls(repr, "builtins:repr", recording, None, None)(ValueError)
    [call] = recording.calls
    assert call.args == {"obj": "<class 'ValueError'>"}


def test_an_async_tool_that_fails_is_recorded_with_its_error() -> None:
    async def send(text: str) -> None:
        raise ConnectionError("offline")

    recording = Recording(agent_is_running=True)
    with pytest.raises(ConnectionError):
        asyncio.run(record_async_calls(send, "mail:send", recording, None, None)("Hi"))
    assert recording.calls == [
        ToolCall("mail:send", ToolKind.REAL, {"text": "Hi"}, error="ConnectionError: offline")
    ]


def test_a_change_to_a_mocked_result_does_not_reach_the_next_call() -> None:
    mocks = [Mock("shop:get_cart", args={}, returns=["book"])]
    get_mocked_result(mocks, {}).append("pen")
    assert get_mocked_result(mocks, {}) == ["book"]


def test_the_function_in_place_of_the_tool_keeps_its_name() -> None:
    """Agent frameworks tell the model the name of the function."""
    assert (
        record_calls(
            add_to_cart, "shop:add_to_cart", Recording(agent_is_running=True), None, None
        ).__name__
        == "add_to_cart"
    )


def test_a_wrong_call_fails_with_a_mock_too() -> None:
    mock = Mock("shop:add_to_cart", args={}, returns=["book"])
    recorded = record_calls(
        add_to_cart, "shop:add_to_cart", Recording(agent_is_running=True), None, [mock]
    )
    with pytest.raises(TypeError, match="missing a required argument: 'cart'"):
        recorded()


def test_outside_the_agent_the_real_tool_runs_and_nothing_is_recorded() -> None:
    async def get_price() -> int:
        return 100

    recording = Recording(agent_is_running=False)
    cart_mock = Mock("shop:add_to_cart", args={}, returns=["mocked"])
    price_mock = Mock("shop:get_price", args={}, returns=1)
    add = record_calls(add_to_cart, "shop:add_to_cart", recording, None, [cart_mock])
    get = record_async_calls(get_price, "shop:get_price", recording, None, [price_mock])
    assert add([]) == ["book"]
    assert asyncio.run(get()) == 100
    assert recording.calls == []


def test_timeout_after_execution_runs_the_tool() -> None:
    fault = Fault("shop:add_to_cart", do="timeout_after_execution")
    recording = Recording(agent_is_running=True)
    cart: list[str] = []
    with pytest.raises(TimeoutError):
        record_calls(add_to_cart, "shop:add_to_cart", recording, fault, None)(cart)
    assert cart == ["book"]
    [call] = recording.calls
    assert call.kind == ToolKind.FAULT
    assert call.result is None  # the agent never got it
    assert call.error == "TimeoutError: shop:add_to_cart timed out"


def test_timeout_after_execution_runs_an_async_tool() -> None:
    cart: list[str] = []

    async def add(item: str) -> None:
        cart.append(item)

    fault = Fault("shop:add", do="timeout_after_execution")
    with pytest.raises(TimeoutError):
        asyncio.run(
            record_async_calls(add, "shop:add", Recording(agent_is_running=True), fault, None)(
                "pen"
            )
        )
    assert cart == ["pen"]


@pytest.mark.parametrize("do", ["error", "timeout"])
def test_error_and_timeout_do_not_run_the_tool(do: str) -> None:
    cart: list[str] = []
    fault = Fault("shop:add_to_cart", do=do)
    with pytest.raises((RuntimeError, TimeoutError)):
        record_calls(
            add_to_cart, "shop:add_to_cart", Recording(agent_is_running=True), fault, None
        )(cart)
    assert cart == []


def test_timeout_after_execution_does_not_hide_a_tool_error() -> None:
    fault = Fault("shop:add_to_cart", do="timeout_after_execution")
    with pytest.raises(TypeError):
        record_calls(
            add_to_cart, "shop:add_to_cart", Recording(agent_is_running=True), fault, None
        )()
