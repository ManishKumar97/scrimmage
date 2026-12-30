"""Runs inside the agent's own process. Calls the agent's function once and saves what happened.

runner.py starts it with two words, the function and a file for the outcome. It sends the input,
the faults, the mocks and the expected tools as JSON on stdin.
"""

import asyncio
import importlib
import inspect
import json
import sys
import traceback
from dataclasses import asdict
from pathlib import Path
from typing import Any

from scrimmage.config import Fault, Mock
from scrimmage.tool_calls import ToolCall, convert_for_json, replace_tools


def main() -> None:
    function, outcome_file = sys.argv[1:]
    given = json.load(sys.stdin)
    faults = [Fault(**fault) for fault in given["faults"]]
    mocks = [Mock(**mock) for mock in given["mocks"]]
    calls: list[ToolCall] = []
    result = error = None
    try:
        # Before the agent is imported, so that it finds the replaced tools and not the real ones.
        replace_tools(faults, mocks, given["expected_tools"], calls)
        result = convert_for_json(call_agent(function, given["input"]))
    except Exception as exc:
        traceback.print_exc()  # shows the customer where it crashed
        error = f"{type(exc).__name__}: {exc}"
    outcome = {"result": result, "error": error, "calls": [asdict(call) for call in calls]}
    Path(outcome_file).write_text(json.dumps(outcome), encoding="utf-8")


def call_agent(function: str, given: str | dict[str, Any] | None) -> Any:
    """Import the function, such as shop.agent:answer, and call it with the input."""
    module, name = function.split(":")
    agent = getattr(importlib.import_module(module), name)
    if given is None:
        result = agent()
    elif isinstance(given, dict):
        result = agent(**given)
    else:
        result = agent(given)
    if inspect.iscoroutine(result):  # the function is an async def
        return asyncio.run(result)
    return result


if __name__ == "__main__":
    main()
