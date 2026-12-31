"""Saves and reads what happened in each run, in the folder scrimmage-runs."""

import json
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

from scrimmage.config import Test
from scrimmage.runner import Run
from scrimmage.tool_calls import format_now


def create_folder(runs: Path) -> Path:
    """Create the folder of one scrimmage test in runs, such as 2026-12-31T00-15-02.480Z."""
    folder = runs / format_now().replace(":", "-")
    folder.mkdir(parents=True)
    # Git ignores only this folder, because runs can be a folder of the customer.
    (folder / ".gitignore").write_text("*\n")
    return folder


def create_test_folder(folder: Path, number: int, test: Test) -> Path:
    """Create the folder of one test, such as 1-order-status.

    The number keeps two names apart that differ only in characters a file name cannot have.
    """
    name = re.sub(r"[^\w-]+", "-", test.name)[:50]
    test_folder = folder / f"{number}-{name}"
    test_folder.mkdir()
    return test_folder


def save_run(file: Path, number: int, test: Test, run: Run, failures: list[str]) -> None:
    """Save one run as JSON."""
    record = {
        "test": test.name,
        "run": number,
        "passed": not failures,
        "failures": failures,
        "started_at": run.started_at,
        "duration_seconds": run.duration_seconds,
        "trace_id": run.trace_id,
        "input": test.input,
        "answer": run.result,
        "calls": [asdict(call) for call in run.calls],
    }
    text = json.dumps(record, indent=2, ensure_ascii=False)
    file.write_text(text + "\n", encoding="utf-8", errors="backslashreplace")


def find_newest_folder(runs: Path) -> Path | None:
    """Return the folder of the last scrimmage test that has a run, or None.

    runs can also be the folder of one scrimmage test itself, such as one downloaded from CI.
    """
    # The names are times, so the last name is the newest.
    folders = [runs, *sorted(runs.glob("*/"), reverse=True)]
    return next((folder for folder in folders if any(folder.glob("*/run-*.json"))), None)


def read_runs(folder: Path) -> dict[str, list[dict[str, Any]]]:
    """Return the saved runs of each test by its name. Each one also gets the path of its log."""
    runs: dict[str, list[dict[str, Any]]] = {}
    for file in folder.glob("*/run-*.json"):
        record = json.loads(file.read_text(encoding="utf-8"))
        log_file = file.with_suffix(".log")
        record["log"] = log_file if log_file.exists() else None
        runs.setdefault(record["test"], []).append(record)
    for records in runs.values():
        records.sort(key=lambda record: record["run"])
    return runs
