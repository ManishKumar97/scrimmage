"""Tests of scrimmage test --records DIR, which chooses the folder that holds the records."""

import os
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from conftest import ACME, Project
from fakes.openai_server import FakeOpenAI
from scrimmage.cli import main

pytestmark = [pytest.mark.usefixtures("signals_kept"), pytest.mark.slow]

StartFake = Callable[[list[str]], FakeOpenAI]
needs_a_normal_user = pytest.mark.skipif(os.getuid() == 0, reason="root can write anywhere")


def run_test(project: Project, fake: FakeOpenAI, records: Path) -> tuple[int, str, str]:
    """Run scrimmage test with --records and return its exit code, output and errors."""
    project.monkeypatch.setenv("OPENAI_BASE_URL", fake.base_url)
    project.monkeypatch.setenv("OPENAI_API_KEY", "test")
    code = main(["test", str(project.toml), "--records", str(records)])
    captured = project.capsys.readouterr()
    return code, captured.out, captured.err


def mode_of(folder: Path) -> int:
    return stat.S_IMODE(folder.stat().st_mode)


@contextmanager
def folder_mode(folder: Path, mode: int) -> Iterator[None]:
    """Change the mode of a folder, then put it back so pytest can remove the folder."""
    before = mode_of(folder)
    folder.chmod(mode)
    try:
        yield
    finally:
        folder.chmod(before)


@needs_a_normal_user
def test_records_goes_to_a_new_private_folder_that_show_can_read(
    project: Project, fake_openai: StartFake, tmp_path: Path
) -> None:
    records = tmp_path / "new" / "records"
    # A project folder can be read-only, such as one mounted into a container.
    with folder_mode(project.root, 0o500):
        code, output, errors = run_test(project, fake_openai(ACME), records)
    assert (code, errors) == (0, "")
    assert not (project.root / "scrimmage-runs").exists()
    assert mode_of(records) == 0o700
    assert (records / ".gitignore").read_text() == "*\n"

    (test_folder,) = [path for path in records.iterdir() if path.is_dir()]
    assert (test_folder / "result.json").is_file()
    first_line = f"scrimmage test: 1 test, 2 rows, 6 runs; records in {test_folder}"
    assert output.startswith(first_line)

    assert main(["show", str(test_folder)]) == 0
    assert project.capsys.readouterr().out.startswith(first_line)


def test_the_config_folder_is_never_changed_by_records(
    project: Project, fake_openai: StartFake
) -> None:
    project.root.chmod(0o700)
    before = set(project.root.iterdir())
    code, _, errors = run_test(project, fake_openai(ACME), project.root)
    assert (code, errors) == (0, "")
    assert mode_of(project.root) == 0o700
    (test_folder,) = set(project.root.iterdir()) - before
    assert (test_folder / "result.json").is_file()


# A folder that cannot hold the records stops the test before the first run


@needs_a_normal_user
def test_a_folder_of_another_owner_is_refused(project: Project, fake_openai: StartFake) -> None:
    folder = Path("/usr")  # owned by root
    before = mode_of(folder)
    code, output, errors = run_test(project, fake_openai([]), folder)
    assert (code, output) == (2, "")
    assert errors == (
        "scrimmage: --records /usr is owned by uid 0; point it at a folder inside it, "
        "such as /usr/scrimmage-runs\n"
    )
    assert mode_of(folder) == before


@needs_a_normal_user
def test_a_new_folder_under_a_read_only_one_is_refused(
    project: Project, fake_openai: StartFake, tmp_path: Path
) -> None:
    parent = tmp_path / "read-only"
    parent.mkdir()
    records = parent / "new" / "records"
    with folder_mode(parent, 0o500):
        code, output, errors = run_test(project, fake_openai([]), records)
    assert (code, output) == (2, "")
    assert errors == f"scrimmage: --records {records}: Permission denied\n"


@needs_a_normal_user
@pytest.mark.parametrize(
    ("mode", "problem"),
    [
        (
            0o755,
            "has mode 755, which lets others in; run chmod 700 on it, or point it at a new "
            "folder inside it, such as {folder}/scrimmage-runs",
        ),
        (0o500, "has mode 500, so you cannot write into it; run chmod 700 on it"),
        (0o600, "has mode 600, so you cannot write into it; run chmod 700 on it"),
    ],
    ids=["open_to_others", "no_write", "no_enter"],
)
def test_an_existing_folder_with_a_wrong_mode_is_refused_and_left_alone(
    project: Project, fake_openai: StartFake, tmp_path: Path, mode: int, problem: str
) -> None:
    folder = tmp_path / "records"
    folder.mkdir(mode=0o700)
    with folder_mode(folder, mode):
        code, output, errors = run_test(project, fake_openai([]), folder)
        assert mode_of(folder) == mode
    assert (code, output) == (2, "")
    assert errors == f"scrimmage: --records {folder} {problem.format(folder=folder)}\n"
    assert list(folder.iterdir()) == []
