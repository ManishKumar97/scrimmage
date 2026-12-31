"""Starts the agent for a test and brings back what happened."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from scrimmage.config import Config, Test
from scrimmage.redaction import find_secrets, redact_text
from scrimmage.tool_calls import ToolCall, format_now, read_calls
from scrimmage.tracing import create_traceparent, get_trace_id


@dataclass(frozen=True)
class Run:
    """One run of the agent."""

    result: Any  # the agent's answer, which can be nothing
    error: str | None  # why it did not finish, or None
    calls: list[ToolCall] = field(default_factory=list[ToolCall])  # in the order they were made
    verify_result: Any = None  # what the verify function returned
    verify_error: str | None = None  # why the verify function did not finish, or None
    # compare=False, so that two runs are equal whenever they were made.
    started_at: str = field(default="", compare=False)
    duration_seconds: float = field(default=0, compare=False)
    trace_id: str = field(default="", compare=False)
    secrets: dict[str, str] = field(default_factory=dict[str, str], compare=False, repr=False)


def set_up_environment(config: Config, function: str, log_file: Path) -> str | None:
    """Call the setup function of the environment and return its error, or None."""
    given: dict[str, Any] = {
        "input": None,
        "setup": None,
        "faults": [],
        "mocks": [],
        "expected_tools": [],
        "verify": None,
    }
    run = run_function(config, function, given, log_file)
    return None if run.error is None else redact_text(run.error, run.secrets)


def run_agent(config: Config, test: Test, log_file: Path) -> Run:
    """Call the agent once for a test. Everything it prints goes to the log file."""
    given = {
        "input": test.input,
        "setup": test.setup,
        "faults": [asdict(fault) for fault in test.faults],
        "mocks": [asdict(mock) for mock in test.mocks],
        "expected_tools": [call.tool for call in test.expect.calls],
        "verify": test.expect.verify,
    }
    return run_function(config, config.agent.function, given, log_file)


def run_function(config: Config, function: str, given: dict[str, Any], log_file: Path) -> Run:
    """Call the function in a process of its own, so that nothing is left from an earlier run."""
    timeout = config.agent.timeout_seconds
    error = None
    traceparent = create_traceparent()
    environment = {
        "PYTHONUNBUFFERED": "1",  # a crash must not lose the last prints
        "TRACEPARENT": traceparent,
    }
    started_at = format_now()
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as folder, log_file.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "scrimmage.agent_process", function, folder],
            cwd=config.root,
            env=os.environ | environment,
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=log,
            start_new_session=True,  # a group of its own, so that kill_group can stop all of it
        )
        try:
            process.communicate(json.dumps(given).encode(), timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_group(process)
            error = f"timed out after {timeout}s"
        except KeyboardInterrupt:  # the user pressed Ctrl+C
            kill_group(process)
            clean_log(log_file, read_secrets(Path(folder, "found-secrets.json")))
            raise
        outcome_file = Path(folder, "outcome.json")
        if error is None and not outcome_file.exists():  # it ended itself, as sys.exit does
            error = f"process exited with code {process.returncode}"
        if error is None:
            outcome = json.loads(outcome_file.read_text(encoding="utf-8"))
        else:
            outcome = {"result": None, "error": error}
        calls = read_calls(Path(folder, "calls.jsonl"))
        secrets = read_secrets(Path(folder, "found-secrets.json"))
    clean_log(log_file, secrets)
    duration = round(time.monotonic() - start, 3)
    return Run(
        **outcome,
        calls=calls,
        started_at=started_at,
        duration_seconds=duration,
        trace_id=get_trace_id(traceparent),
        secrets=secrets,
    )


def read_secrets(secrets_file: Path) -> dict[str, str]:
    """Return the secrets of our own environment and those the agent loaded."""
    secrets = find_secrets(os.environ)
    if secrets_file.exists():
        secrets |= json.loads(secrets_file.read_text(encoding="utf-8"))
    return secrets


def clean_log(log_file: Path, secrets: dict[str, str]) -> None:
    """Hide the secrets in the log, and delete it when nothing was printed."""
    # As bytes, because reading as text would change the line ends of a progress bar.
    text = log_file.read_bytes().decode(errors="surrogateescape")
    if text:
        log_file.write_bytes(redact_text(text, secrets).encode(errors="surrogateescape"))
    else:
        log_file.unlink()


def kill_group(process: subprocess.Popen[bytes]) -> None:
    """Stop the process and every process it started, such as a browser or an MCP server."""
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()
