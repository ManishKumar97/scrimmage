"""The build of Scrimmage that is running: its git commit, and whether its source differed.

`current()` gives `{"commit": ..., "dirty": ..., "from": ...}`. `from` says how the commit was
learned, because the two ways are different evidence:

- `stamp`: the build wrote `scrimmage/_build.json` into the package (see hatch_build.py in the
  repository). A wheel, an sdist and `pip install git+https://...` carry one. A source tree with
  no git gets a stamp whose commit is null.
- `checkout`: an editable install, whose package folder sits in a git checkout. The commit and
  the dirty flag are read when the command starts, because a stamp made at install time would
  go stale at the next commit.
- `none`: neither, such as a copy of `src/` on PYTHONPATH.

`null` means unknown. It never means clean.

This is the one place the runner starts `git`. It does so only for an editable checkout, never
in the agent's process, with a fixed argument list and no shell, and gives null on any failure.
"""

import functools
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import cast

STAMP = "_build.json"
# What the sdist holds; the same list as INPUTS in the repository's hatch_build.py.
INPUTS = ["src", "pyproject.toml", "README.md", "LICENSE", "hatch_build.py"]
SECONDS = 5.0
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

Build = dict[str, object]


def unknown(source: str) -> Build:
    return {"commit": None, "dirty": None, "from": source}


def stamped(folder: Path) -> Build | None:
    """The stamp in the package folder, or None when it has none or holds something else."""
    try:
        loaded: object = json.loads((folder / STAMP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(loaded, dict):
        return None
    doc = cast(dict[str, object], loaded)
    if set(doc) != {"commit", "dirty"}:
        return None
    commit, dirty = doc["commit"], doc["dirty"]
    if commit is not None and not (isinstance(commit, str) and COMMIT.fullmatch(commit)):
        return None
    if dirty is not None and not isinstance(dirty, bool):
        return None
    return {"commit": commit, "dirty": dirty, "from": "stamp"}


def git(root: Path, deadline: float, *args: str) -> str | None:
    """Standard output of one git command in root, or None on any failure or at the deadline."""
    left = deadline - time.monotonic()
    if left <= 0:
        return None
    # No GIT_DIR, GIT_WORK_TREE or other GIT_ variable from the caller picks another repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        # The one start of a process in this module; test_security_claims.py counts it.
        done = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "--no-optional-locks", "-C", str(root), *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=left,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def checkout(folder: Path) -> Build:
    """The commit of the checkout an editable install runs from. Both None when git cannot say."""
    root = folder.parent.parent
    deadline = time.monotonic() + SECONDS
    # Only a repository that tracks this project's pyproject.toml may name its commit.
    tracked = git(root, deadline, "ls-files", "--error-unmatch", "pyproject.toml")
    commit = git(root, deadline, "rev-parse", "HEAD") if tracked is not None else None
    changed = None
    if commit is not None:
        changed = git(
            root, deadline, "status", "--porcelain", "--untracked-files=all", "--", *INPUTS
        )
    if commit is None or changed is None or not COMMIT.fullmatch(commit.strip()):
        return unknown("checkout")
    return {"commit": commit.strip(), "dirty": bool(changed.strip()), "from": "checkout"}


def read(folder: Path) -> Build:
    """The build of the scrimmage package in folder.

    A stamp is believed where a build wrote it: in an installed wheel, which has no src/ layout,
    and in an unpacked sdist, which has PKG-INFO beside its pyproject.toml. In a source tree a
    stamp file is only a file someone put there, so git is asked instead."""
    root = folder.parent.parent
    in_a_source_tree = folder.parent.name == "src" and (root / "pyproject.toml").is_file()
    if not in_a_source_tree or (root / "PKG-INFO").is_file():
        return stamped(folder) or unknown("none")
    return checkout(folder)


_LOCK = threading.Lock()


@functools.cache
def _current() -> Build:
    return read(Path(__file__).parent)


def current() -> Build:
    """The build of this process's scrimmage, read once and kept: a commit made while a command
    runs does not change what the command reports. One lock, so rows that finish together never
    each run git."""
    with _LOCK:
        return dict(_current())


def describe(build: Build) -> str:
    """The build as `scrimmage --version` shows it, after the version."""
    commit, dirty = build["commit"], build["dirty"]
    if not isinstance(commit, str):
        return "(commit unknown)"
    state = ", dirty" if dirty is True else ", clean" if dirty is False else ""
    return f"(commit {commit[:12]}{state})"
