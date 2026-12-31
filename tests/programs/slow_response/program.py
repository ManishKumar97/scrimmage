"""Starts another process, then waits for a reply that takes too long."""

import os
import subprocess
import time
from pathlib import Path

os.environ["MODEL_API_KEY"] = "key-1234567890"  # as an agent with a .env file does


def ask_model() -> None:
    time.sleep(60)


def wait_for_reply(pid_file: str) -> None:
    print(f"key {os.environ['MODEL_API_KEY']}")
    child = subprocess.Popen(["sleep", "60"])
    Path(pid_file).write_text(str(child.pid))
    ask_model()
