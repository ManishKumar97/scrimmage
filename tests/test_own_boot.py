"""Scrimmage tells its own startup file, _boot/sitecustomize.py, from one of the team's."""

import os
from pathlib import Path

import pytest

import scrimmage
from scrimmage.asgi_gate import is_own_boot

OWN_FILE = Path(scrimmage.__file__).parent / "_boot" / "sitecustomize.py"


def test_its_own_file_is_known_by_any_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert OWN_FILE.is_file()
    assert is_own_boot(str(OWN_FILE))

    monkeypatch.chdir(tmp_path)
    assert is_own_boot(os.path.relpath(OWN_FILE))

    Path("file-link.py").symlink_to(OWN_FILE)
    assert is_own_boot("file-link.py")

    Path("folder-link").symlink_to(OWN_FILE.parent)
    assert is_own_boot("folder-link/sitecustomize.py")


@pytest.mark.parametrize("folder", ["scrimmage", "other-venv/scrimmage/_boot"])
def test_a_file_in_another_folder_named_scrimmage_is_not_its_own(
    folder: str, tmp_path: Path
) -> None:
    assert not is_own_boot(str(tmp_path / folder / "sitecustomize.py"))
