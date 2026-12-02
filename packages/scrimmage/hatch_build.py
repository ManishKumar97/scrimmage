"""A hatchling build hook: stamps the git commit into the package it builds.

The stamp is `scrimmage/_build.json`: `{"commit": "<hex>" | null, "dirty": true | false | null}`.
It holds nothing else, so two clean builds of one commit are byte-identical.
The stamp goes into the sdist and the wheel through a temporary file; the working tree is
never written. An editable build gets no stamp, which would go stale at the next commit;
scrimmage reads the checkout when it runs.

Only the standard library and the `git` binary are used, so the build needs nothing more
than hatchling itself.
"""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

STAMP = "_build.json"
# What the sdist holds. A change in any of these changes what is installed; nothing else does.
INPUTS = ["src", "pyproject.toml", "README.md", "LICENSE", "hatch_build.py"]
SECONDS = 5


def git(root: Path, *args: str) -> str | None:
    """Standard output of one git command in root, or None when it fails or runs too long."""
    # No GIT_DIR, GIT_WORK_TREE or other GIT_ variable from the caller picks another repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        done = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "--no-optional-locks", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=SECONDS,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def from_git(root: Path) -> dict[str, Any]:
    """The commit and the dirty flag, or both None when root is not a tracked checkout."""
    unknown: dict[str, Any] = {"commit": None, "dirty": None}
    # Only a repository that tracks this project's own pyproject.toml may name its commit, so a
    # folder inside some other repository cannot borrow that repository's commit.
    if git(root, "ls-files", "--error-unmatch", "pyproject.toml") is None:
        return unknown
    commit = git(root, "rev-parse", "HEAD")
    changed = git(root, "status", "--porcelain", "--untracked-files=all", "--", *INPUTS)
    if commit is None or changed is None:
        return unknown
    return {"commit": commit.strip(), "dirty": bool(changed.strip())}


class CustomBuildHook(BuildHookInterface):  # type: ignore[misc]
    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if version == "editable":
            return
        root = Path(self.root)
        # In an unpacked sdist (PKG-INFO sits beside pyproject.toml) the stamp is already in the
        # tree, and git is never run. In a source tree a stamp file is only a file someone put
        # there, so the stamp is made from git and replaces it.
        if (root / "PKG-INFO").is_file() and (root / "src" / "scrimmage" / STAMP).is_file():
            return
        folder = Path(tempfile.mkdtemp(prefix="scrimmage-stamp-"))
        self.folder = folder
        stamp = folder / STAMP
        stamp.write_text(json.dumps(from_git(root), sort_keys=True) + "\n", encoding="utf-8")
        stamp.chmod(0o644)
        # The sdist keeps the package under src/; the wheel puts it at the top.
        inside = "src/scrimmage" if self.target_name == "sdist" else "scrimmage"
        build_data["force_include"][str(stamp)] = f"{inside}/{STAMP}"

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        folder = getattr(self, "folder", None)
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
