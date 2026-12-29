"""Tests of scrimmage path, for a service whose start command cannot go through scrimmage-run."""

import subprocess
import sys
from pathlib import Path

import pytest

from scrimmage import cli, run_command
from test_service import BIN, Bench, bench

__all__ = ["bench"]


@pytest.mark.slow
def test_it_prints_only_the_folder_that_scrimmage_run_puts_first(tmp_path: Path) -> None:
    """It runs in an empty folder with no settings, so it needs no token and no scrimmage.toml."""
    print_pythonpath = [sys.executable, "-c", "import os; print(os.environ['PYTHONPATH'])"]
    expected = subprocess.check_output(
        [BIN / "scrimmage-run", *print_pythonpath], env={}, text=True
    )

    result = subprocess.run(
        [BIN / "scrimmage", "path"], cwd=tmp_path, env={}, capture_output=True, text=True
    )
    assert result.returncode == 0
    assert result.stdout == expected
    assert result.stderr == ""
    assert Path(result.stdout).is_absolute()
    assert list(tmp_path.iterdir()) == []


def test_a_folder_that_is_not_on_disk_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A zipped install has no real folder that PYTHONPATH could name."""
    missing = tmp_path / "scrimmage.zip" / "_boot"
    monkeypatch.setattr(run_command, "BOOT", missing)

    assert cli.main(["path"]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert f"{missing} is not a folder on disk" in output.err
    assert "install scrimmage from its wheel" in output.err


@pytest.mark.slow
def test_a_service_started_with_the_folder_on_pythonpath_is_protected(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["path"]) == 0
    folder = capsys.readouterr().out.strip()
    service = bench.start(bare=True, PYTHONPATH=folder)
    unmocked_test = (
        '\n[[test]]\nname = "no-stock-mock"\nquestion = "Where is order 1234?"\n'
        'expect = ["shipped"]\n'
        '\n[[test.mock]]\ncall = "tool:get_order"\nreturns = "shipped, Oct 30"\n'
    )

    code, output = bench.test(service.port, tests=unmocked_test)
    assert code == 2, output
    runs = [run for name, run in bench.summaries().items() if name.startswith("run-")]
    assert sorted(run["outcome"] for run in runs) == ["answered", "refused call"]


@pytest.mark.slow
def test_a_service_started_with_a_wrong_folder_is_not_tested(bench: Bench, tmp_path: Path) -> None:
    service = bench.start(bare=True, PYTHONPATH=str(tmp_path))

    code, output = bench.test(service.port)
    assert code == 3, output
    assert "x-scrimmage-run does not reach Scrimmage" in output
    assert "PYTHONPATH beginning with the folder scrimmage path prints" in output
    assert not any(name.startswith("run-") for name in bench.summaries())
