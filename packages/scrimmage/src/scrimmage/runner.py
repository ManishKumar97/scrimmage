"""Starts the agent for a test and brings back what happened."""

import json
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


def run_agent(config: Config, test: Test) -> Run:
    """Call the agent once, in a process of its own, so that nothing is left from an earlier run."""
    given = {
        "input": test.input,
        "faults": [asdict(fault) for fault in test.faults],
        "mocks": [asdict(mock) for mock in test.mocks],
        "expected_tools": [call.tool for call in test.expect.calls],
        "verify": test.expect.verify,
    }
    with tempfile.TemporaryDirectory() as folder:
        outcome_file = Path(folder) / "outcome.json"
        process = subprocess.run(
            [sys.executable, "-m", "scrimmage.agent_process", config.agent.function, outcome_file],
            cwd=config.root,
            input=json.dumps(given).encode(),
        )
        if not outcome_file.exists():  # the agent ended the process itself, as sys.exit does
            return Run(None, f"process exited with code {process.returncode}")
        outcome = json.loads(outcome_file.read_text(encoding="utf-8"))
    for call in outcome["calls"]:
        call["kind"] = ToolKind(call["kind"])  # JSON has no enum, so it came as a text
    outcome["calls"] = [ToolCall(**call) for call in outcome["calls"]]
    return Run(**outcome)
