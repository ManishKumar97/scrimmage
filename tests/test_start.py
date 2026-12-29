"""python -m scrimmage.start calls the agent's function and writes its answer to a file."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scrimmage import mocks
from scrimmage.start import main


@pytest.fixture
def answer_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    file = tmp_path / "answer.txt"
    monkeypatch.setenv("SCRIMMAGE_ANSWER_FILE", str(file))
    return file


def test_a_value_that_is_not_text_needs_a_path_and_writes_no_answer(answer_file: Path) -> None:
    assert main(["start", "starter_agents:as_dict", "hi"]) == 1
    assert not answer_file.exists()
    assert main(["start", "starter_agents:as_dict", "hi", "reply"]) == 0
    assert answer_file.read_text() == "HI"


def test_a_text_enum_is_judged_by_its_value_not_its_name(answer_file: Path) -> None:
    assert main(["start", "starter_agents:as_text_enum", "hi"]) == 0
    assert answer_file.read_text() == "still pending, no date"


def test_without_an_answer_file_the_answer_is_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("SCRIMMAGE_ANSWER_FILE", raising=False)
    assert main(["start", "starter_agents:as_async", "hi"]) == 0
    assert capsys.readouterr().out == "async: hi\n"


def test_the_starter_needs_a_function_and_a_question(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["start"]) == 2
    assert "usage" in capsys.readouterr().err


def test_an_annotation_that_cannot_be_resolved_leaves_the_value_as_written() -> None:
    def tool() -> "NoSuchType":  # type: ignore[name-defined]  # noqa: F821
        raise AssertionError

    assert mocks.build({"a": 1}, None, tool, []) == {"a": 1}


@pytest.mark.slow
@pytest.mark.parametrize("function", ["def run", "async def run"])
def test_the_teams_own_asyncio_py_never_runs(
    function: str, tmp_path: Path, answer_file: Path
) -> None:
    libs = tmp_path / "libs"
    libs.mkdir()
    for folder in (tmp_path, libs):
        (folder / "asyncio.py").write_text("raise RuntimeError('the wrong asyncio was imported')\n")
    (tmp_path / "bot.py").write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(libs)!r})\n"
        f"{function}(question):\n    return 'ok: ' + question\n"
    )
    env = {name: value for name, value in os.environ.items() if name != "SCRIMMAGE_TOKEN"}
    # Python puts the working folder, which holds the first asyncio.py, on the import path.
    result = subprocess.run(
        [sys.executable, "-m", "scrimmage.start", "bot:run", "hi"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert answer_file.read_text() == "ok: hi"
