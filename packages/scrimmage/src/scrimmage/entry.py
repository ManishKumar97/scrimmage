"""The scrimmage command starts here, then hands over to cli.py.

With --json the output must be one JSON document, even if a signal arrives.
So this file uses only the standard library and sets the signal handlers before the
slower cli.py import. A Ctrl-C in that time is recorded in `pending`, not a crash.
"""

import signal
import sys
from types import FrameType

STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)
pending: list[str] = []  # the first stop signal, kept until cli.py or the runner acts on it


def note(signum: int, frame: FrameType | None) -> None:
    """Record the signal instead of stopping now. Only the first one is kept."""
    del frame
    if not pending:
        pending.append(signal.Signals(signum).name)


def main() -> None:
    # Only for --json. Without it a person reads the output, and a normal Ctrl-C is fine.
    if "--json" in sys.argv[1:]:
        for sig in STOP_SIGNALS:
            signal.signal(sig, note)
    from scrimmage import cli  # the slow import, now safe from Ctrl-C

    sys.exit(cli.main(process=True))
