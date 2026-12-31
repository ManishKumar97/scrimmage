"""Starts another process, then waits for a reply that takes too long."""

import subprocess
import time
from pathlib import Path


def wait_for_reply(pid_file: str) -> None:
    child = subprocess.Popen(["sleep", "60"])
    Path(pid_file).write_text(str(child.pid))
    time.sleep(60)
