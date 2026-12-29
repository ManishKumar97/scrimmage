"""Runs inside the agent's own process. Calls the agent's function once and saves what it returns.

runner.py starts it with two words, the function and a file for the result, and sends the input
as JSON on stdin.
"""

import asyncio
import importlib
import inspect
import json
import sys
import traceback
from pathlib import Path
from typing import Any


def main() -> None:
    function, result_file = sys.argv[1:]
    given = json.load(sys.stdin)
    try:
        outcome = {"result": convert_for_json(call_agent(function, given)), "error": None}
    except Exception as exc:
        traceback.print_exc()  # shows the customer where it crashed
        outcome = {"result": None, "error": f"{type(exc).__name__}: {exc}"}
    Path(result_file).write_text(json.dumps(outcome), encoding="utf-8")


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


def convert_for_json(result: Any) -> Any:
    """Return the result, or its text form when JSON cannot hold it, such as an object."""
    try:
        json.dumps(result)
    except (TypeError, ValueError):
        return repr(result)
    return result


if __name__ == "__main__":
    main()
