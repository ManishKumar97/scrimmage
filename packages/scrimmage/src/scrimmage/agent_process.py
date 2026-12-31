"""Runs inside the agent's own process. Calls the agent and saves what happened.

The setup of the test runs before the agent and verify runs after it, both with the real tools.

runner.py starts it with two words, the agent's function and a folder for the outcome. It sends
the names of the other functions, the input, the faults, the mocks and the expected tools as JSON.
"""

import asyncio
import importlib
import inspect
import json
import os
import sys
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opentelemetry import context

from scrimmage.config import Fault, Mock
from scrimmage.model_calls import record_model_calls
from scrimmage.recording import Recording
from scrimmage.redaction import find_secrets
from scrimmage.tool_calls import convert_for_json, replace_tools


def main() -> None:
    function, folder = sys.argv[1:]
    given = json.load(sys.stdin)
    faults = [Fault(**fault) for fault in given["faults"]]
    mocks = [Mock(**mock) for mock in given["mocks"]]
    recording = Recording(Path(folder, "spans.jsonl"), os.environ["TRACEPARENT"])
    outcome: dict[str, Any] = {"result": None, "error": None}
    failed_in = ""  # the setup function while it runs, to name it when it fails
    context.attach(recording.run_context)  # so that the customer's own spans are in the trace too
    try:
        # Before the agent is imported, so that it finds the replaced tools and not the real ones.
        replace_tools(faults, mocks, given["expected_tools"], recording)
        record_model_calls(recording)
        if given["setup"] is not None:
            failed_in = f"{given['setup']}: "
            run_if_coroutine(import_function(given["setup"])())
            failed_in = ""
        recording.agent_is_running = True
        import_function(function)
        save_secrets(folder)  # before the call, because a run that is stopped has secrets too
        answer = call_agent(function, given["input"])
        recording.agent_is_running = False
        outcome["result"] = convert_for_json(answer)
    except Exception as exc:
        outcome["error"] = failed_in + describe_error(exc)
    else:
        if given["verify"] is not None:
            outcome |= call_verify(given["verify"], answer)
    save_secrets(folder)
    Path(folder, "outcome.json").write_text(json.dumps(outcome), encoding="utf-8")


def save_secrets(folder: str) -> None:
    """Tell runner.py the secrets of this process. The agent can load them from a .env file."""
    Path(folder, "found-secrets.json").write_text(
        json.dumps(find_secrets(os.environ)), encoding="utf-8"
    )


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
    """Print the stack trace, without the lines of Scrimmage itself, and return the error."""
    trace = traceback.TracebackException.from_exception(exc)
    own_code = (
        str(Path(__file__).parent),
        str(Path(importlib.__file__).parent),
        "<frozen importlib",
    )
    lines = [line for line in trace.stack if not line.filename.startswith(own_code)]
    trace.stack = traceback.StackSummary.from_list(lines)
    print("".join(trace.format()), end="", file=sys.stderr)
    return f"{type(exc).__name__}: {exc}"


if __name__ == "__main__":
    main()
