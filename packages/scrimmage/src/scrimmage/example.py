"""scrimmage init --example: write the order bot and its scrimmage.toml into a new folder.

The files ship in the wheel under templates/quickstart, each saved with a .tmpl suffix so no
tool treats the bot as Scrimmage's own code, and are written out without it.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

DEFAULT_FOLDER = Path("scrimmage-example")
SUFFIX = ".tmpl"


@dataclass
class Written:
    """The files an example run wrote, relative to its folder, or why it wrote none."""

    files: list[str]
    problems: list[str]


def templates() -> dict[str, bytes]:
    """Every template file by the path it is written to, scrimmage.toml first."""
    found: dict[str, bytes] = {}

    def walk(folder: Traversable, prefix: str) -> None:
        for item in sorted(folder.iterdir(), key=lambda entry: entry.name):
            if item.is_dir():
                walk(item, f"{prefix}{item.name}/")
            elif item.name.endswith(SUFFIX):
                found[f"{prefix}{item.name.removesuffix(SUFFIX)}"] = item.read_bytes()

    walk(resources.files("scrimmage") / "templates" / "quickstart", "")
    return dict(sorted(found.items(), key=lambda pair: (pair[0] != "scrimmage.toml", pair[0])))


def write(folder: Path) -> Written:
    """Write the example into a new or empty folder. Never over a file, even one that appears
    while it writes: a refusal leaves nothing behind."""
    files = templates()
    shown = str(folder)
    if os.path.lexists(folder) and (folder.is_symlink() or not folder.is_dir()):
        return Written([], [f"{shown} exists and is not a folder; name a new folder"])
    if folder.is_dir() and any(folder.iterdir()):
        return Written(
            [],
            [
                f"{shown} is not empty, and scrimmage init --example never replaces a file; "
                "name a new or empty folder"
            ],
        )
    existed = folder.is_dir()
    made: list[Path] = []
    name = ""
    try:
        for name, content in files.items():
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "xb") as output:  # exclusive: a file or a symlink there is refused
                made.append(target)
                output.write(content)
    except OSError as exc:
        for target in made:
            with contextlib.suppress(OSError):
                target.unlink()
        for target in reversed(made):
            with contextlib.suppress(OSError):
                target.parent.rmdir()  # only a folder it made: any other is not empty
        if not existed:
            with contextlib.suppress(OSError):
                folder.rmdir()
        reason = "it exists" if isinstance(exc, FileExistsError) else exc.strerror
        problem = f"could not write {shown}/{name}: {reason}; nothing was written"
        return Written([], [problem])
    return Written(list(files), [])
