"""Records the calls an agent makes to its tools, inside the agent's own process.

A tool is a function of the customer. It is replaced by a function that records each call. A fault
or a mock of the test answers in place of the real tool. Without one, the real tool runs.
"""

import copy
import functools
import importlib
import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from scrimmage.config import Fault, Mock


class ToolKind(StrEnum):
    """What answers a call to a tool."""

    REAL = "real"
    MOCK = "mock"
    FAULT = "fault"


@dataclass
class ToolCall:
    """One call the agent made to a tool."""

    tool: str  # the function, such as shop.tools:get_order
    kind: ToolKind
    args: dict[str, Any]
    result: Any = None  # what the agent got back
    error: str | None = None  # what the agent got as an error, or None


def replace_tools(
    faults: list[Fault], mocks: list[Mock], expected_tools: list[str], calls: list[ToolCall]
) -> None:
    """Replace each tool that the test names, each one once. All their calls go into one list."""
    for fault in faults:
        replace_tool(fault.tool, calls, fault=fault)

    mocks_by_tool: dict[str, list[Mock]] = {}  # a tool can have a mock for each order, for example
    for mock in mocks:
        mocks_by_tool.setdefault(mock.tool, []).append(mock)
    for tool, mocks_of_tool in mocks_by_tool.items():
        replace_tool(tool, calls, mocks=mocks_of_tool)

    already_replaced = {fault.tool for fault in faults} | set(mocks_by_tool)
    for tool in dict.fromkeys(expected_tools):  # the same list without repeats
        if tool not in already_replaced:
            replace_tool(tool, calls)


def replace_tool(
    tool: str,
    calls: list[ToolCall],
    fault: Fault | None = None,
    mocks: list[Mock] | None = None,
) -> None:
    """Put a function that records its calls in place of the tool, such as shop.tools:get_order."""
    module_name, function_name = tool.split(":")
    module = importlib.import_module(module_name)
    real_tool = getattr(module, function_name)
    if inspect.iscoroutinefunction(real_tool):  # the tool is an async def
        recording_tool = record_async_calls(real_tool, tool, calls, fault, mocks)
    else:
        recording_tool = record_calls(real_tool, tool, calls, fault, mocks)
    setattr(module, function_name, recording_tool)


def record_calls(
    real_tool: Callable[..., Any],
    tool: str,
    calls: list[ToolCall],
    fault: Fault | None,
    mocks: list[Mock] | None,
) -> Callable[..., Any]:
    """Return a function that the agent calls in place of the real tool."""

    @functools.wraps(real_tool)  # keeps the name and the docstring of the real tool
    def recording_tool(*args: Any, **kwargs: Any) -> Any:
        call = ToolCall(tool, ToolKind.REAL, get_args_by_name(real_tool, args, kwargs))
        calls.append(call)
        try:
            if fault:
                call.kind = ToolKind.FAULT
                raise_fault(fault)
            if mocks:
                call.kind = ToolKind.MOCK
                check_args_fit(real_tool, args, kwargs)
                result = get_mocked_result(mocks, call.args)
            else:
                result = real_tool(*args, **kwargs)
        except Exception as exc:
            call.error = f"{type(exc).__name__}: {exc}"
            raise  # the agent has to see the error too
        call.result = convert_for_json(result)
        return result

    return recording_tool


def record_async_calls(
    real_tool: Callable[..., Any],
    tool: str,
    calls: list[ToolCall],
    fault: Fault | None,
    mocks: list[Mock] | None,
) -> Callable[..., Any]:
    """The same as record_calls for an async tool. The only difference is the await."""

    @functools.wraps(real_tool)
    async def recording_tool(*args: Any, **kwargs: Any) -> Any:
        call = ToolCall(tool, ToolKind.REAL, get_args_by_name(real_tool, args, kwargs))
        calls.append(call)
        try:
            if fault:
                call.kind = ToolKind.FAULT
                raise_fault(fault)
            if mocks:
                call.kind = ToolKind.MOCK
                check_args_fit(real_tool, args, kwargs)
                result = get_mocked_result(mocks, call.args)
            else:
                result = await real_tool(*args, **kwargs)
        except Exception as exc:
            call.error = f"{type(exc).__name__}: {exc}"
            raise
        call.result = convert_for_json(result)
        return result

    return recording_tool


def raise_fault(fault: Fault) -> None:
    """Fail in the way the test says."""
    if fault.do == "timeout":
        raise TimeoutError(f"{fault.tool} timed out")
    raise RuntimeError(f"{fault.tool} failed")


def get_mocked_result(mocks: list[Mock], call_args: dict[str, Any]) -> Any:
    """Return the value of the first mock that fits the arguments of the call.

    A tool with mocks never really runs, so a call that fits none of them is an error.
    """
    for mock in mocks:
        if args_match(call_args, mock.args):
            return copy.deepcopy(mock.returns)  # the agent may change it, the mock must not
    raise LookupError(f"no mock of {mocks[0].tool} fits the arguments {call_args}")


def args_match(call_args: dict[str, Any], wanted_args: dict[str, Any]) -> bool:
    """True if the call has every wanted argument with the same value. It may have others too."""
    return all(
        name in call_args and call_args[name] == value for name, value in wanted_args.items()
    )


def check_args_fit(
    real_tool: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> None:
    """Raise TypeError for a wrong call, such as one without order_id, as the real tool would."""
    inspect.signature(real_tool).bind(*args, **kwargs)


def get_args_by_name(
    real_tool: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Give each argument its name, so get_order("1234") becomes {"order_id": "1234"}."""
    try:
        args_by_name = inspect.signature(real_tool).bind(*args, **kwargs).arguments
    except TypeError:  # a wrong call, so only the arguments that came with a name are known
        args_by_name = kwargs
    return {name: convert_for_json(value) for name, value in args_by_name.items()}


def convert_for_json(value: Any) -> Any:
    """Return a copy of the value, or its text form when JSON cannot hold it, such as an object."""
    try:
        return json.loads(json.dumps(value))
    except (TypeError, ValueError):
        return repr(value)
