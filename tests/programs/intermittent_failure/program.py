"""Fails in some runs, as an agent does when the model is slow or gives another answer."""

from pathlib import Path


def get_order_status(run_log: str) -> str:
    """Count the runs in a file, because each run is a new process."""
    file = Path(run_log)
    run = len(file.read_text()) + 1 if file.exists() else 1
    file.write_text("x" * run)
    if run in (2, 3):
        raise TimeoutError("no response from the model")
    if run == 4:
        return "Please contact support."
    return "The order is shipped."
