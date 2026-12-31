"""Records the calls an agent makes to its tools, inside the agent's own process.

A tool is a function of the customer. It is replaced by a function that records each call. A fault
or a mock of the test answers in place of the real tool. Without one, the real tool runs.
"""

import copy
import functools
import importlib
import inspect
import json
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from scrimmage.compare import args_match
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
    # compare=False, so that two calls are equal whenever they were made.
    number: int = field(default=0, compare=False)  # 1 for the first call of the run
    started_at: str = field(default="", compare=False)
    duration_seconds: float | None = field(default=None, compare=False)  # None if it never ended


@dataclass
class Recording:
    """The calls of one run. Outside the agent, all tools are the real ones.

    Each call is written to the file when it starts and again when it ends. So a run that is
    stopped still shows its calls, also the one that never ended.
    """

    calls_file: Path
    calls: list[ToolCall] = field(default_factory=list[ToolCall])  # in the order they were made
    agent_is_running: bool = False
    # An agent can call tools from several threads, and two calls must not get the same number.
    lock: threading.Lock = field(default_factory=threading.Lock)

    def start_call(self, tool: str, kind: ToolKind, args: dict[str, Any]) -> ToolCall:
        with self.lock:
            call = ToolCall(tool, kind, args, number=len(self.calls) + 1, started_at=format_now())
            self.calls.append(call)
        self.save(call)
        return call

    def end_call(
        self, call: ToolCall, start: float, result: Any = None, error: str | None = None
    ) -> None:
        call.result, call.error = result, error
        call.duration_seconds = round(time.monotonic() - start, 3)
        self.save(call)

    def save(self, call: ToolCall) -> None:
        with self.lock, self.calls_file.open("a", encoding="utf-8") as file:
            file.write(json.dumps(asdict(call)) + "\n")


def read_calls(calls_file: Path) -> list[ToolCall]:
    """Read the calls of a run. The last line of a call is the newest."""
    calls: dict[int, ToolCall] = {}
    if calls_file.exists():
        for line in calls_file.read_text(encoding="utf-8").splitlines(keepends=True):
            if line.endswith("\n"):  # without it, the run was stopped while writing the line
                call = json.loads(line)
                call["kind"] = ToolKind(call["kind"])  # JSON has no enum, so it came as a text
                calls[call["number"]] = ToolCall(**call)
    return list(calls.values())


def replace_tools(
    faults: list[Fault], mocks: list[Mock], expected_tools: list[str], recording: Recording
) -> None:
    """Replace each tool that the test names, each one once. All use the same recording."""
    for fault in faults:
        replace_tool(fault.tool, recording, fault=fault)

    mocks_by_tool: dict[str, list[Mock]] = {}  # a tool can have a mock for each order, for example
    for mock in mocks:
        mocks_by_tool.setdefault(mock.tool, []).append(mock)
    for tool, mocks_of_tool in mocks_by_tool.items():
        replace_tool(tool, recording, mocks=mocks_of_tool)

    already_replaced = {fault.tool for fault in faults} | set(mocks_by_tool)
    for tool in dict.fromkeys(expected_tools):  # the same list without repeats
        if tool not in already_replaced:
            replace_tool(tool, recording)


def replace_tool(
    tool: str,
    recording: Recording,
    fault: Fault | None = None,
    mocks: list[Mock] | None = None,
) -> None:
    """Put a function that records its calls in place of the tool, such as shop.tools:get_order."""
    module_name, function_name = tool.split(":")
    module = importlib.import_module(module_name)
    real_tool = getattr(module, function_name)
    if inspect.iscoroutinefunction(real_tool):  # the tool is an async def
        recording_tool = record_async_calls(real_tool, tool, recording, fault, mocks)
    else:
        recording_tool = record_calls(real_tool, tool, recording, fault, mocks)
    setattr(module, function_name, recording_tool)


def record_calls(
    real_tool: Callable[..., Any],
    tool: str,
    recording: Recording,
    fault: Fault | None,
    mocks: list[Mock] | None,
) -> Callable[..., Any]:
    """Return a function that the agent calls in place of the real tool."""
    kind = get_kind(fault, mocks)

    @functools.wraps(real_tool)  # keeps the name and the docstring of the real tool
    def recording_tool(*args: Any, **kwargs: Any) -> Any:
        if not recording.agent_is_running:
            return real_tool(*args, **kwargs)
        call = recording.start_call(tool, kind, get_args_by_name(real_tool, args, kwargs))
        start = time.monotonic()
        try:
            if fault:
                if fault.do == "timeout_after_execution":
                    real_tool(*args, **kwargs)  # takes effect, but the agent gets a timeout
                raise_fault(fault)
            if mocks:
                check_args_fit(real_tool, args, kwargs)
                result = get_mocked_result(mocks, call.args)
            else:
                result = real_tool(*args, **kwargs)
        except Exception as exc:
            recording.end_call(call, start, error=f"{type(exc).__name__}: {exc}")
            raise  # the agent has to see the error too
        recording.end_call(call, start, result=convert_for_json(result))
        return result

    return recording_tool


def record_async_calls(
    real_tool: Callable[..., Any],
    tool: str,
    recording: Recording,
    fault: Fault | None,
    mocks: list[Mock] | None,
) -> Callable[..., Any]:
    """The same as record_calls for an async tool. The only difference is the await."""
    kind = get_kind(fault, mocks)

    @functools.wraps(real_tool)
    async def recording_tool(*args: Any, **kwargs: Any) -> Any:
        if not recording.agent_is_running:
            return await real_tool(*args, **kwargs)
        call = recording.start_call(tool, kind, get_args_by_name(real_tool, args, kwargs))
        start = time.monotonic()
        try:
            if fault:
                if fault.do == "timeout_after_execution":
                    await real_tool(*args, **kwargs)
                raise_fault(fault)
            if mocks:
                check_args_fit(real_tool, args, kwargs)
                result = get_mocked_result(mocks, call.args)
            else:
                result = await real_tool(*args, **kwargs)
        except Exception as exc:
            recording.end_call(call, start, error=f"{type(exc).__name__}: {exc}")
            raise
        recording.end_call(call, start, result=convert_for_json(result))
        return result

    return recording_tool


def get_kind(fault: Fault | None, mocks: list[Mock] | None) -> ToolKind:
    if fault:
        return ToolKind.FAULT
    return ToolKind.MOCK if mocks else ToolKind.REAL


def raise_fault(fault: Fault) -> None:
    """Raise the error of the fault. Both kinds of timeout look the same to the agent."""
    if fault.do == "error":
        raise RuntimeError(f"{fault.tool} failed")
    raise TimeoutError(f"{fault.tool} timed out")


def get_mocked_result(mocks: list[Mock], call_args: dict[str, Any]) -> Any:
    """Return the value of the first mock that fits the arguments of the call.

    A tool with mocks never really runs, so a call that fits none of them is an error.
    """
    for mock in mocks:
        if args_match(call_args, mock.args):
            return copy.deepcopy(mock.returns)  # the agent may change it, the mock must not
    raise LookupError(f"no mock for {format_call(mocks[0].tool, call_args)}")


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


def format_call(tool: str, args: dict[str, Any]) -> str:
    """Return a call as text, such as shop.tools:get_order(order_id='1234')."""
    return f"{tool}{format_args(args)}" if args else tool


def format_args(args: dict[str, Any]) -> str:
    """Return arguments as text, such as (order_id='1234')."""
    return f"({', '.join(f'{name}={value!r}' for name, value in args.items())})"


def convert_for_json(value: Any) -> Any:
    """Return a copy of the value, or its text form when JSON cannot hold it, such as an object."""
    try:
        return json.loads(json.dumps(value))
    except (TypeError, ValueError):
        return repr(value)


def format_now() -> str:
    """Return the time in UTC, such as 2026-12-31T00:15:02.480Z."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
