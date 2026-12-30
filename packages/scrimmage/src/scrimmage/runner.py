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

    result: Any  # what its function returned, which can be nothing
    error: str | None  # why it did not finish, or None
    calls: list[ToolCall] = field(default_factory=list[ToolCall])  # in the order they were made


def run_agent(config: Config, test: Test) -> Run:
    """Call the agent once, in a process of its own, so that nothing is left from an earlier run."""
    given = {
        "input": test.input,
        "faults": [asdict(fault) for fault in test.faults],
        "mocks": [asdict(mock) for mock in test.mocks],
        "expected_tools": [call.tool for call in test.expect.calls],
    }
    with tempfile.TemporaryDirectory() as folder:
        outcome_file = Path(folder) / "outcome.json"
        process = subprocess.run(
            [sys.executable, "-m", "scrimmage.agent_process", config.agent.function, outcome_file],
            cwd=config.root,
            input=json.dumps(given).encode(),
        )
        if not outcome_file.exists():  # the agent ended the process itself, as sys.exit does
            return Run(None, f"its process ended early, with exit code {process.returncode}")
        outcome = json.loads(outcome_file.read_text(encoding="utf-8"))
    for call in outcome["calls"]:
        call["kind"] = ToolKind(call["kind"])  # JSON has no enum, so it came as a text
    calls = [ToolCall(**call) for call in outcome["calls"]]
    return Run(outcome["result"], outcome["error"], calls)
