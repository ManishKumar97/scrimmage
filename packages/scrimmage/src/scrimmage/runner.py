"""Starts the agent for a test and brings back what it returned."""

import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scrimmage.config import Config, Test


@dataclass(frozen=True)
class Run:
    """One run of the agent."""

    result: Any  # what its function returned, which can be nothing
    error: str | None  # why it did not finish, or None


def run_agent(config: Config, test: Test) -> Run:
    """Call the agent once, in a process of its own, so that nothing is left from an earlier run."""
    with tempfile.TemporaryDirectory() as folder:
        result_file = Path(folder) / "result.json"
        process = subprocess.run(
            [sys.executable, "-m", "scrimmage.agent_process", config.agent.function, result_file],
            cwd=config.root,
            input=json.dumps(test.input).encode(),
        )
        if not result_file.exists():  # the agent ended the process itself, as sys.exit does
            return Run(None, f"its process ended early, with exit code {process.returncode}")
        return Run(**json.loads(result_file.read_text(encoding="utf-8")))
