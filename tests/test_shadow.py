"""Tests that a project's own scrimmage.py is never imported in place of Scrimmage."""

from pathlib import Path

import pytest

import scrimmage
from scrimmage import cli

# Anything that imports this file fails.
WRONG_MODULE = 'raise RuntimeError("the wrong scrimmage was imported")\n'


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """An agent that needs no model, with one test that passes."""
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "bot.py").write_text('def run(question):\n    return "hello"\n')
    (folder / "scrimmage.toml").write_text(
        '[agent]\nfunction = "bot:run"\nmax_cost_usd = "none"\n'
        '[[test]]\nname = "greeting"\nquestion = "hi"\nexpect = ["hello"]\n'
    )
    return folder


@pytest.mark.slow
def test_a_scrimmage_py_next_to_the_agent_is_not_imported(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", "")
    (project / "scrimmage.py").write_text(WRONG_MODULE)
    assert cli.main(["test", str(project / "scrimmage.toml")]) == 0


@pytest.mark.parametrize("command", ["check", "test", "init --probe"])
@pytest.mark.usefixtures("signals_kept")
def test_a_scrimmage_py_on_pythonpath_is_refused_before_anything_runs(
    command: str,
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    libs = tmp_path / "libs"
    libs.mkdir()
    (libs / "scrimmage.py").write_text(WRONG_MODULE)
    monkeypatch.setenv("PYTHONPATH", str(libs))
    files_before = set(tmp_path.rglob("*"))

    if command == "init --probe":
        draft = str(project / "draft.toml")
        code = cli.main(["init", str(project), "--probe", "bot:run", "--out", draft])
    else:
        code = cli.main([command, str(project / "scrimmage.toml")])

    error = capsys.readouterr().err
    assert code == 2
    assert f"{libs}/scrimmage.py would be imported as scrimmage by the agent" in error
    assert "Rename it, or remove its folder from PYTHONPATH" in error
    assert set(tmp_path.rglob("*")) == files_before


@pytest.mark.parametrize(
    ("pythonpath", "folder"),
    [("libs", "libs"), ("/usr/lib:", ".")],
    ids=["relative folder", "empty entry"],
)
def test_pythonpath_is_read_from_the_agents_folder(
    pythonpath: str,
    folder: str,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The agent starts in its own folder, wherever the scrimmage command runs."""
    wrong_module = project / folder / "scrimmage.py"
    wrong_module.parent.mkdir(exist_ok=True)
    wrong_module.write_text(WRONG_MODULE)
    monkeypatch.setenv("PYTHONPATH", pythonpath)

    assert cli.main(["check", str(project / "scrimmage.toml")]) == 2
    assert f"{wrong_module} would be imported as scrimmage" in capsys.readouterr().err


def test_the_installed_scrimmage_is_accepted_on_pythonpath(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = Path(scrimmage.__file__).parent.parent
    monkeypatch.setenv("PYTHONPATH", str(installed))
    assert cli.main(["check", str(project / "scrimmage.toml")]) == 0


def test_a_folder_named_scrimmage_without_python_code_is_accepted(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "scrimmage").mkdir()
    monkeypatch.setenv("PYTHONPATH", str(project))
    assert cli.main(["check", str(project / "scrimmage.toml")]) == 0
