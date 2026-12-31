"""Runs inside the agent's own process. Calls the agent, then verify, and saves what happened.

runner.py starts it with two words, the agent's function and a file for the outcome. It sends the
input, the faults, the mocks, the expected tools and the verify function as JSON on stdin.
"""

import asyncio
import importlib
import inspect
import json
import sys
import traceback
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from scrimmage.config import Fault, Mock
from scrimmage.tool_calls import Recording, convert_for_json, replace_tools


def main() -> None:
    function, outcome_file = sys.argv[1:]
    given = json.load(sys.stdin)
    faults = [Fault(**fault) for fault in given["faults"]]
    mocks = [Mock(**mock) for mock in given["mocks"]]
    recording = Recording()
    outcome: dict[str, Any] = {"result": None, "error": None}
    try:
        # Before the agent is imported, so that it finds the replaced tools and not the real ones.
        replace_tools(faults, mocks, given["expected_tools"], recording)
        answer = call_agent(function, given["input"])
        outcome["result"] = convert_for_json(answer)
    except Exception as exc:
        outcome["error"] = describe_error(exc)
    else:
        if given["verify"] is not None:
            recording.agent_is_done = True  # from here on every tool is the real one
            outcome |= call_verify(given["verify"], answer)
    outcome["calls"] = [asdict(call) for call in recording.calls]
    Path(outcome_file).write_text(json.dumps(outcome), encoding="utf-8")


def call_agent(path: str, given: str | dict[str, Any] | None) -> Any:
    """Call the agent's function with the input of the test."""
    function = import_function(path)
    if given is None:
        return run_if_coroutine(function())
    if isinstance(given, dict):
        return run_if_coroutine(function(**given))
    return run_if_coroutine(function(given))


def call_verify(path: str, answer: Any) -> dict[str, Any]:
    """Call the verify function with the very object that the agent returned."""
    try:
        verified = run_if_coroutine(import_function(path)(answer))
    except (Exception, SystemExit) as exc:  # the agent did finish, so its outcome must be saved
        return {"verify_error": describe_error(exc)}
    return {"verify_result": convert_for_json(verified)}


def import_function(path: str) -> Callable[..., Any]:
    """Import a function, such as shop.agent:answer."""
    module, name = path.split(":")
    return getattr(importlib.import_module(module), name)


def run_if_coroutine(result: Any) -> Any:
    """Return the result. An async def gives a coroutine, which has to run first."""
    return asyncio.run(result) if inspect.iscoroutine(result) else result


def describe_error(exc: BaseException) -> str:
    """Show the customer where it crashed, and return the error as one text."""
    traceback.print_exception(exc)
    return f"{type(exc).__name__}: {exc}"


if __name__ == "__main__":
    main()
