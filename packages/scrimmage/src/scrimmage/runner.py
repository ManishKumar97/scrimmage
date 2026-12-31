"""Starts the agent for a test and brings back what happened."""

import json
import os
import signal
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from scrimmage.config import Config, Test
from scrimmage.tool_calls import ToolCall, ToolKind


@dataclass(frozen=True)
class Run:
    """One run of the agent."""

    result: Any  # the agent's answer, which can be nothing
    error: str | None  # why it did not finish, or None
    calls: list[ToolCall] = field(default_factory=list[ToolCall])  # in the order they were made
    verify_result: Any = None  # what the verify function returned
    verify_error: str | None = None  # why the verify function did not finish, or None


def set_up_environment(config: Config, function: str) -> str | None:
    """Call the setup function of the environment and return its error, or None."""
    given: dict[str, Any] = {
        "input": None,
        "setup": None,
        "faults": [],
        "mocks": [],
        "expected_tools": [],
        "verify": None,
    }
    return run_function(config, function, given).error


def run_agent(config: Config, test: Test) -> Run:
    """Call the agent once for a test."""
    given = {
        "input": test.input,
        "setup": test.setup,
        "faults": [asdict(fault) for fault in test.faults],
        "mocks": [asdict(mock) for mock in test.mocks],
        "expected_tools": [call.tool for call in test.expect.calls],
        "verify": test.expect.verify,
    }
    return run_function(config, config.agent.function, given)


def run_function(config: Config, function: str, given: dict[str, Any]) -> Run:
    """Call the function in a process of its own, so that nothing is left from an earlier run."""
    timeout = config.agent.timeout_seconds
    with tempfile.TemporaryDirectory() as folder:
        outcome_file = Path(folder) / "outcome.json"
        process = subprocess.Popen(
            [sys.executable, "-m", "scrimmage.agent_process", function, outcome_file],
            cwd=config.root,
            stdin=subprocess.PIPE,
            start_new_session=True,  # a group of its own, so that kill_group can stop all of it
        )
        try:
            process.communicate(json.dumps(given).encode(), timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_group(process)
            return Run(None, f"timed out after {timeout}s")
        except KeyboardInterrupt:  # the user pressed Ctrl+C
            kill_group(process)
            raise
        if not outcome_file.exists():  # the agent ended the process itself, as sys.exit does
            return Run(None, f"process exited with code {process.returncode}")
        outcome = json.loads(outcome_file.read_text(encoding="utf-8"))
    for call in outcome["calls"]:
        call["kind"] = ToolKind(call["kind"])  # JSON has no enum, so it came as a text
    outcome["calls"] = [ToolCall(**call) for call in outcome["calls"]]
    return Run(**outcome)


def kill_group(process: subprocess.Popen[bytes]) -> None:
    """Stop the process and every process it started, such as a browser or an MCP server."""
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()
