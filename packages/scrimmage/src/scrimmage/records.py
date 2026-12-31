"""Saves and reads the runs, in the folder scrimmage-runs.

Each scrimmage test has a file traces.jsonl, with one line for each run. A line holds the spans of
the run as OTLP JSON. The first span is the run itself, and the others are its steps.
"""

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scrimmage import spans
from scrimmage.config import Config, Test
from scrimmage.runner import Run
from scrimmage.spans import Span, format_time

TRACES = "traces.jsonl"


@dataclass(frozen=True)
class SavedRun:
    """One run, read from the file."""

    span: Span  # the run itself
    steps: list[Span]
    log_file: Path | None  # None when the agent printed nothing


def create_folder(runs: Path) -> Path:
    """Create the folder of one scrimmage test in runs, such as 2026-12-31T00-15-02.480Z."""
    folder = runs / format_time(time.time_ns()).replace(":", "-")
    folder.mkdir(parents=True)
    # Git ignores only this folder, because runs can be a folder of the customer.
    (folder / ".gitignore").write_text("*\n")
    return folder


def name_log(folder: Path, test_number: int, test: Test, run_number: int) -> Path:
    """Return the path of a log, such as 1-order-status-run-7.log.

    The first number keeps two tests apart whose names differ only in characters that a file name
    cannot have.
    """
    name = re.sub(r"[^\w-]+", "-", test.name)[:50]
    return folder / f"{test_number}-{name}-run-{run_number}.log"


def save_run(
    settings: Config, test: Test, run_number: int, run: Run, failures: list[str], log_file: Path
) -> None:
    """Add one run to the file of its folder."""
    attributes: dict[str, Any] = {
        spans.OPERATION: "invoke_agent",
        spans.AGENT_NAME: settings.agent.function,
        spans.TEST_NAME: test.name,
        spans.TEST_RESULT: "fail" if failures else "pass",
        spans.RUN_NUMBER: run_number,
    }
    if test.input is not None:
        attributes[spans.INPUT] = format_message("user", test.input)
    if run.result is not None:
        attributes[spans.OUTPUT] = format_message("assistant", run.result)
    if failures:
        attributes[spans.FAILURES] = failures
        attributes[spans.ERROR_TYPE] = "test_failed"
    if log_file.exists():
        attributes[spans.LOG_FILE] = log_file.name
    span = Span(
        name=f"invoke_agent {settings.agent.function}",
        trace_id=run.trace_id,
        span_id=run.span_id,
        parent_id=None,
        start_ns=run.start_ns,
        end_ns=run.end_ns,
        attributes=attributes,
        error=failures[0] if failures else None,
    )
    scope = {
        "scope": {"name": "scrimmage"},
        "spans": [spans.to_otlp(step) for step in (span, *run.spans)],
    }
    resource = {"attributes": spans.to_otlp_attributes({"service.name": "scrimmage"})}
    line = json.dumps({"resourceSpans": [{"resource": resource, "scopeSpans": [scope]}]})
    with (log_file.parent / TRACES).open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def format_message(role: str, content: Any) -> str:
    """Return a text as a message of OpenTelemetry. Anything else becomes JSON text."""
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    message = {"role": role, "parts": [{"type": "text", "content": text}]}
    return json.dumps([message], ensure_ascii=False)


def read_message(messages: str) -> str:
    return json.loads(messages)[0]["parts"][0]["content"]


def find_newest_folder(runs: Path) -> Path | None:
    """Return the folder of the last scrimmage test that has a run, or None.

    runs can also be the folder of one scrimmage test itself, such as one downloaded from CI.
    """
    # The names are times, so the last name is the newest.
    folders = [runs, *sorted(runs.glob("*/"), reverse=True)]
    return next((folder for folder in folders if (folder / TRACES).exists()), None)


def read_runs(folder: Path) -> dict[str, list[SavedRun]]:
    """Return the saved runs of each test by its name."""
    runs: dict[str, list[SavedRun]] = {}
    for line in (folder / TRACES).read_text(encoding="utf-8").splitlines():
        [resource] = json.loads(line)["resourceSpans"]
        span, *steps = (spans.from_otlp(step) for step in resource["scopeSpans"][0]["spans"])
        log_name = span.attributes.get(spans.LOG_FILE)
        saved = SavedRun(span, steps, folder / log_name if log_name else None)
        runs.setdefault(span.attributes[spans.TEST_NAME], []).append(saved)
    return runs
