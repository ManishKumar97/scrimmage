"""Tests of scrimmage init --example, which writes the example order bot and replaces no file."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scrimmage import example
from scrimmage.cli import main
from test_cli_json import messages, validate

FILES = ["scrimmage.toml", "acme/__init__.py", "acme/agent.py", "acme/tools.py"]
TEMPLATES = Path(example.__file__).parent / "templates" / "quickstart"


def files_in(folder: Path) -> dict[str, bytes]:
    """Return the content of every file in a folder, by its path."""
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_it_writes_the_example_and_says_what_to_run_next(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "order-bot"
    assert main(["init", "--example", str(folder)]) == 0
    assert files_in(folder) == {name: (TEMPLATES / f"{name}.tmpl").read_bytes() for name in FILES}
    assert capsys.readouterr().out.splitlines() == [
        f"scrimmage init --example: wrote 4 files in {folder}",
        *[f"  {folder / name}" for name in FILES],
        f"next: cd {folder}, then run scrimmage check",
    ]


def test_the_default_folder_may_exist_when_it_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "scrimmage-example"
    folder.mkdir()
    assert main(["init", "--example"]) == 0
    assert set(files_in(folder)) == set(FILES)


def test_a_folder_that_is_not_empty_is_left_as_it_was(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    linked = tmp_path / "linked.toml"
    linked.write_text("keep me")
    folder = tmp_path / "order-bot"
    folder.mkdir()
    (folder / "scrimmage.toml").symlink_to(linked)
    assert main(["init", "--example", str(folder)]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "never replaces a file" in output.err
    assert linked.read_text() == "keep me"
    assert files_in(folder) == {"scrimmage.toml": b"keep me"}


def test_a_file_in_place_of_the_folder_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "order-bot"
    file.write_text("keep me")
    assert main(["init", "--example", str(file)]) == 2
    assert "is not a folder" in capsys.readouterr().err
    assert file.read_text() == "keep me"


def test_a_failure_halfway_leaves_nothing_behind(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second write fails because "a" is already a file, so it cannot be a folder.
    monkeypatch.setattr(example, "templates", lambda: {"a": b"1", "a/b": b"2"})
    folder = tmp_path / "order-bot"
    assert main(["init", "--example", str(folder)]) == 2
    assert "nothing was written" in capsys.readouterr().err
    assert not folder.exists()


@pytest.mark.parametrize("option", ["--out", "--probe"])
def test_an_option_that_does_not_fit_example_is_refused(option: str, tmp_path: Path) -> None:
    folder = tmp_path / "order-bot"
    with pytest.raises(SystemExit) as stop:
        main(["init", "--example", str(folder), option, "x"])
    assert stop.value.code == 2
    assert not folder.exists()


def test_the_json_report_names_the_files_or_the_mistake(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "order-bot"
    assert main(["init", "--example", str(folder), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    validate(report)
    assert report["status"] == "ok"
    assert report["out"] == str(folder / "scrimmage.toml")
    assert report["example"] == {"folder": str(folder), "files": FILES}

    # The folder now holds files, so a second time is refused.
    assert main(["init", "--example", str(folder), "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    validate(report)
    assert report["status"] == "mistake"
    assert report["out"] is None
    assert "example" not in report
    assert "never replaces a file" in messages(report, "mistakes")[0]


@pytest.mark.slow
def test_the_example_passes_ruff_pyright_and_scrimmage_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "order-bot"
    assert main(["init", "--example", str(folder)]) == 0
    python = sys.executable
    subprocess.run([python, "-m", "ruff", "check"], cwd=folder, check=True)
    subprocess.run([python, "-m", "pyright", "--pythonpath", python], cwd=folder, check=True)
    assert main(["check", str(folder / "scrimmage.toml")]) == 0
    assert "note:" not in capsys.readouterr().out
