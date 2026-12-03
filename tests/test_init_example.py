"""scrimmage init --example writes the order bot from the wheel, and never over a file."""

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import Project
from fakes.openai_server import FakeOpenAI
from scrimmage import example
from scrimmage.cli import main
from test_cli_json import validate

FILES = {"scrimmage.toml", "acme/__init__.py", "acme/agent.py", "acme/tools.py"}
Fake = Callable[[list[str]], FakeOpenAI]
TREE = Path(example.__file__).parent / "templates" / "quickstart"


def tree(root: Path) -> dict[str, bytes]:
    """Every file and symlink under a folder, with its bytes."""
    return {
        str(p.relative_to(root)): p.read_bytes() if p.is_file() else b"<not a file>"
        for p in sorted(root.rglob("*"))
    }


def test_it_writes_exactly_the_template_files_and_says_what_to_run_next(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "order-bot"
    assert main(["init", "--example", str(folder)]) == 0
    out = capsys.readouterr().out
    written = tree(folder)
    assert set(written) - {"acme"} == FILES
    for name in FILES:
        assert written[name] == (TREE / f"{name}.tmpl").read_bytes()
    assert not [p for p in folder.rglob("*") if p.suffix == ".tmpl"]
    assert f"wrote 4 files in {folder}" in out
    assert all(f"  {folder / name}" in out for name in FILES)
    assert f"next: cd {folder}, then run scrimmage check" in out


def test_the_folder_defaults_to_scrimmage_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--example"]) == 0
    assert set(tree(tmp_path / "scrimmage-example")) - {"acme"} == FILES


def test_a_second_run_into_the_same_folder_exits_2_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "order-bot"
    assert main(["init", "--example", str(folder)]) == 0
    (folder / "scrimmage.toml").write_text("mine = true\n")
    (folder / "notes.txt").write_text("kept\n")
    before = tree(folder)
    capsys.readouterr()
    assert main(["init", "--example", str(folder)]) == 2
    captured = capsys.readouterr()
    assert "never replaces a file" in captured.err
    assert captured.out == ""
    assert tree(folder) == before


def test_a_symlink_where_a_template_file_would_go_is_refused_and_not_followed(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "order-bot"
    folder.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me\n")
    (folder / "scrimmage.toml").symlink_to(victim)
    assert main(["init", "--example", str(folder)]) == 2
    assert victim.read_text() == "keep me\n"
    assert set(tree(folder)) == {"scrimmage.toml"}


def test_a_file_where_the_folder_would_go_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "order-bot"
    folder.write_text("a file\n")
    assert main(["init", "--example", str(folder)]) == 2
    assert folder.read_text() == "a file\n"


def test_an_existing_empty_folder_is_written_into(tmp_path: Path) -> None:
    folder = tmp_path / "order-bot"
    folder.mkdir()
    assert main(["init", "--example", str(folder)]) == 0
    assert set(tree(folder)) - {"acme"} == FILES


def test_a_file_that_appears_while_writing_is_not_replaced_and_nothing_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second file cannot be made because the first is where its folder would be."""
    monkeypatch.setattr(example, "templates", lambda: {"a": b"1", "a/b": b"2"})
    folder = tmp_path / "order-bot"
    written = example.write(folder)
    assert written.files == []
    assert written.problems and "nothing was written" in written.problems[0]
    assert not folder.exists()


def test_example_takes_no_out_and_no_probe(tmp_path: Path) -> None:
    for flag in (["--out", str(tmp_path / "x.toml")], ["--probe", "m:f"]):
        with pytest.raises(SystemExit) as stop:
            main(["init", "--example", str(tmp_path / "order-bot"), *flag])
        assert stop.value.code == 2
    assert not (tmp_path / "order-bot").exists()


def test_json_names_the_files_and_fits_the_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "order-bot"
    assert main(["init", "--example", str(folder), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    validate(doc)
    assert doc["status"] == "written"
    assert doc["out"] == str(folder / "scrimmage.toml")
    assert doc["example"]["folder"] == str(folder)
    assert doc["example"]["files"][0] == "scrimmage.toml"
    assert set(doc["example"]["files"]) == FILES
    assert (main(["init", "--example", str(folder), "--json"])) == 2
    refused = json.loads(capsys.readouterr().out)
    validate(refused)
    assert refused["status"] == "mistake" and refused["out"] is None
    assert "example" not in refused
    assert refused["mistakes"]


@pytest.mark.slow
def test_the_written_copy_passes_ruff_pyright_and_scrimmage_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "order-bot"
    assert main(["init", "--example", str(folder)]) == 0
    capsys.readouterr()
    for command in (
        [sys.executable, "-m", "ruff", "check", "."],
        [sys.executable, "-m", "pyright", "--pythonpath", sys.executable],
    ):
        done = subprocess.run(command, cwd=folder, capture_output=True, text=True, check=False)
        assert done.returncode == 0, (command, done.stdout, done.stderr)
    assert main(["check", str(folder / "scrimmage.toml")]) == 0
    out = capsys.readouterr().out
    assert "no row would be checked for a write after a failed read" not in out


@pytest.mark.slow
def test_the_written_copy_passes_scrimmage_test_against_the_fake_model_server(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    fake_openai: Fake,
) -> None:
    folder = tmp_path / "order-bot"
    assert main(["init", "--example", str(folder)]) == 0
    project = Project(folder, capsys, monkeypatch)
    # The fake server stands in for the model, and is named as a team names its gateway.
    project.edit(
        'writes   = ["tool:refund_order"]\n',
        'writes   = ["tool:refund_order"]\n'
        'model_hosts = [{host = "127.0.0.1", provider = "openai"}]\n',
    )
    fake = fake_openai(["acme_get_order", "acme_answer|acme_admits"])
    result = project.test(fake)
    assert result.code == 0, result.out + result.err
    assert "reached the gate in any run" not in result.out
