"""Tests of tool_calls.py for the calls that are easy to get wrong."""

import asyncio
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scrimmage.config import Fault, Mock
from scrimmage.recording import Recording
from scrimmage.spans import ToolCall, ToolKind, read_spans, read_tool_calls
from scrimmage.tool_calls import (
    get_mocked_result,
    record_async_calls,
    record_calls,
)

TRACEPARENT = f"00-{'a' * 32}-{'b' * 16}-01"


def start_recording(tmp_path: Path) -> Recording:
    recording = Recording(tmp_path / "spans.jsonl", TRACEPARENT)
    recording.agent_is_running = True
    return recording


def get_calls(recording: Recording) -> list[ToolCall]:
    return read_tool_calls(read_spans(recording.spans_file, end_ns=0))


def add_to_cart(cart: list[str], item: str = "book") -> list[str]:
    cart.append(item)
    return cart


def test_a_call_is_recorded_as_it_was_made(tmp_path: Path) -> None:
    """The tool changes the list, but the record must still show it empty."""
    recording = start_recording(tmp_path)
    recorded = record_calls(add_to_cart, "shop:add_to_cart", recording, None, None)
    cart: list[str] = []
    assert recorded(cart) is cart  # the agent gets the very same object as without Scrimmage
    cart.append("pen")
    [call] = get_calls(recording)
    assert call.args == {"cart": []}
    assert call.result == ["book"]


def test_a_call_that_does_not_fit_the_tool_is_recorded_with_its_error(tmp_path: Path) -> None:
    recording = start_recording(tmp_path)
    recorded = record_calls(add_to_cart, "shop:add_to_cart", recording, None, None)
    with pytest.raises(TypeError):
        recorded([], colour="red")
    [call] = get_calls(recording)
    assert call.args == {"colour": "red"}
    assert (call.error or "").startswith(
        "TypeError: add_to_cart() got an unexpected keyword argument"
    )


def test_an_object_is_recorded_as_text(tmp_path: Path) -> None:
    recording = start_recording(tmp_path)
    record_calls(repr, "builtins:repr", recording, None, None)(ValueError)
    [call] = get_calls(recording)
    assert call.args == {"obj": "<class 'ValueError'>"}


def test_an_async_tool_that_fails_is_recorded_with_its_error(tmp_path: Path) -> None:
    async def send(text: str) -> None:
        raise ConnectionError("offline")

    recording = start_recording(tmp_path)
    with pytest.raises(ConnectionError):
        asyncio.run(record_async_calls(send, "mail:send", recording, None, None)("Hi"))
    assert get_calls(recording) == [
        ToolCall("mail:send", ToolKind.REAL, {"text": "Hi"}, error="ConnectionError: offline")
    ]


def test_a_change_to_a_mocked_result_does_not_reach_the_next_call() -> None:
    mocks = [Mock("shop:get_cart", args={}, returns=["book"])]
    get_mocked_result(mocks, {}).append("pen")
    assert get_mocked_result(mocks, {}) == ["book"]


def test_the_function_in_place_of_the_tool_keeps_its_name(tmp_path: Path) -> None:
    """Agent frameworks tell the model the name of the function."""
    assert (
        record_calls(
            add_to_cart,
            "shop:add_to_cart",
            start_recording(tmp_path),
            None,
            None,
        ).__name__
        == "add_to_cart"
    )


def test_a_wrong_call_fails_with_a_mock_too(tmp_path: Path) -> None:
    mock = Mock("shop:add_to_cart", args={}, returns=["book"])
    recorded = record_calls(
        add_to_cart,
        "shop:add_to_cart",
        start_recording(tmp_path),
        None,
        [mock],
    )
    with pytest.raises(TypeError, match="missing a required argument: 'cart'"):
        recorded()


def test_outside_the_agent_the_real_tool_runs_and_nothing_is_recorded(tmp_path: Path) -> None:
    async def get_price() -> int:
        return 100

    recording = start_recording(tmp_path)
    recording.agent_is_running = False
    cart_mock = Mock("shop:add_to_cart", args={}, returns=["mocked"])
    price_mock = Mock("shop:get_price", args={}, returns=1)
    add = record_calls(add_to_cart, "shop:add_to_cart", recording, None, [cart_mock])
    get = record_async_calls(get_price, "shop:get_price", recording, None, [price_mock])
    assert add([]) == ["book"]
    assert asyncio.run(get()) == 100
    assert get_calls(recording) == []


def test_timeout_after_execution_runs_the_tool(tmp_path: Path) -> None:
    fault = Fault("shop:add_to_cart", do="timeout_after_execution")
    recording = start_recording(tmp_path)
    cart: list[str] = []
    with pytest.raises(TimeoutError):
        record_calls(add_to_cart, "shop:add_to_cart", recording, fault, None)(cart)
    assert cart == ["book"]
    [call] = get_calls(recording)
    assert call.kind == ToolKind.FAULT
    assert call.result is None  # the agent never got it
    assert call.error == "TimeoutError: shop:add_to_cart timed out"


def test_timeout_after_execution_runs_an_async_tool(tmp_path: Path) -> None:
    cart: list[str] = []

    async def add(item: str) -> None:
        cart.append(item)

    fault = Fault("shop:add", do="timeout_after_execution")
    with pytest.raises(TimeoutError):
        asyncio.run(
            record_async_calls(
                add,
                "shop:add",
                start_recording(tmp_path),
                fault,
                None,
            )("pen")
        )
    assert cart == ["pen"]


@pytest.mark.parametrize("do", ["error", "timeout"])
def test_error_and_timeout_do_not_run_the_tool(do: str, tmp_path: Path) -> None:
    cart: list[str] = []
    fault = Fault("shop:add_to_cart", do=do)
    with pytest.raises((RuntimeError, TimeoutError)):
        record_calls(
            add_to_cart,
            "shop:add_to_cart",
            start_recording(tmp_path),
            fault,
            None,
        )(cart)
    assert cart == []


def test_timeout_after_execution_does_not_hide_a_tool_error(tmp_path: Path) -> None:
    fault = Fault("shop:add_to_cart", do="timeout_after_execution")
    with pytest.raises(TypeError):
        record_calls(
            add_to_cart,
            "shop:add_to_cart",
            start_recording(tmp_path),
            fault,
            None,
        )()


def test_a_half_written_call_is_left_out(tmp_path: Path) -> None:
    """A run can be stopped while it writes a line."""
    recording = start_recording(tmp_path)
    record_calls(add_to_cart, "shop:add_to_cart", recording, None, None)([])
    with recording.spans_file.open("a") as file:
        file.write('{"tool": "shop:add_')
    assert len(get_calls(recording)) == 1


def test_calls_from_several_threads_are_all_saved(tmp_path: Path) -> None:
    """A new thread does not know the current span, but its calls belong to the same run."""
    recording = start_recording(tmp_path)
    recorded = record_calls(len, "builtins:len", recording, None, None)
    before = sys.getswitchinterval()
    sys.setswitchinterval(0.000001)  # change threads as often as possible
    try:
        with ThreadPoolExecutor(8) as threads:
            list(threads.map(recorded, ["text"] * 1000))
    finally:
        sys.setswitchinterval(before)
    saved = read_spans(recording.spans_file, end_ns=0)
    assert len(saved) == 1000
    assert {(span.trace_id, span.parent_id) for span in saved} == {("a" * 32, "b" * 16)}


def test_the_opentelemetry_settings_of_the_customer_do_not_change_the_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = {
        "OTEL_SDK_DISABLED": "true",
        "OTEL_TRACES_SAMPLER": "always_off",
        "OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT": "3",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    recording = start_recording(tmp_path)
    record_calls(add_to_cart, "shop:add_to_cart", recording, None, None)(["a long name"])
    [call] = get_calls(recording)
    assert call.result == ["a long name", "book"]
    assert {name: os.environ[name] for name in settings} == settings


def test_a_cancelled_call_is_an_error(tmp_path: Path) -> None:
    async def wait() -> None:
        await asyncio.sleep(60)

    recording = start_recording(tmp_path)
    recorded = record_async_calls(wait, "shop:wait", recording, None, None)
    with pytest.raises(TimeoutError):
        asyncio.run(asyncio.wait_for(recorded(), timeout=0.01))
    [call] = get_calls(recording)
    assert (call.error or "").startswith("CancelledError")
