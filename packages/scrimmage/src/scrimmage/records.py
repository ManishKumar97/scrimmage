"""Saves what happened in each run, in a folder named scrimmage-runs beside scrimmage.toml."""

import json
import re
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from scrimmage.config import Test
from scrimmage.runner import Run


def create_folder(root: Path) -> Path:
    """Create the folder of one scrimmage test, such as scrimmage-runs/2026-12-31T00-15-02.480Z."""
    runs = root / "scrimmage-runs"
    runs.mkdir(exist_ok=True)
    (runs / ".gitignore").write_text("*\n")  # answers and arguments can hold customer data
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    folder = runs / now.replace(":", "-").replace("+00-00", "Z")
    folder.mkdir()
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
        "input": test.input,
        "answer": run.result,
        "calls": [asdict(call) for call in run.calls],
    }
    text = json.dumps(record, indent=2, ensure_ascii=False)
    file.write_text(text + "\n", encoding="utf-8", errors="backslashreplace")
