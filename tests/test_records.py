"""Tests of records.py, the files that each run leaves behind."""

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from scrimmage import cli, config, records

PROGRAMS = Path(__file__).parent / "programs"


def run_program(name: str, tmp_path: Path) -> Path:
    """Run scrimmage test on a copy of a program and return the folder of its runs."""
    shutil.copytree(PROGRAMS / name, tmp_path / name)
    cli.main(["test", str(tmp_path / name / "scrimmage.toml")])
    [folder] = (tmp_path / name / "scrimmage-runs").glob("2*")
    return folder


def test_a_run_that_prints_nothing_leaves_only_its_data(tmp_path: Path) -> None:
    folder = run_program("payment_retry", tmp_path)
    assert sorted(str(file.relative_to(folder)) for file in folder.rglob("run-*")) == [
        "1-payment-retry-with-status-check/run-1.json",
        "2-payment-retry-without-status-check/run-1.json",
    ]
    record = json.loads((folder / "2-payment-retry-without-status-check/run-1.json").read_text())
    times = [record.pop("started_at"), record.pop("duration_seconds")]
    assert re.fullmatch("[0-9a-f]{32}", record.pop("trace_id"))
    for call in record["calls"]:
        times += [call.pop("started_at"), call.pop("duration_seconds")]
    assert None not in times
    call: dict[str, Any] = {
        "tool": "tools:charge_card",
        "kind": "fault",
        "args": {"order_id": "1002"},
        "result": None,
        "error": "TimeoutError: tools:charge_card timed out",
    }
    assert record == {
        "test": "payment-retry-without-status-check",
        "run": 1,
        "passed": False,
        "failures": [
            "tools:charge_card: expected 1 call, actual 2 calls",
            "checks:charged_exactly_once: expected True, actual False",
        ],
        "input": {"order_id": "1002", "check_status": False},
        "answer": "Order 1002 is paid.",
        "calls": [call | {"number": 1}, call | {"number": 2}],
    }


def test_the_output_of_the_agent_goes_to_the_log(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The log has what the agent printed before it ended its process, and the screen has not."""
    folder = run_program("process_exit", tmp_path)
    assert (folder / "1-process-exit-first-run/run-1.log").read_text() == "Goodbye\n"
    assert "Goodbye" not in capfd.readouterr().out


def test_the_stack_trace_shows_only_the_code_of_the_customer(tmp_path: Path) -> None:
    folder = run_program("agent_error", tmp_path)
    program = folder.parent.parent / "program.py"
    assert (folder / "1-database-error-first-run/run-1.log").read_text() == (
        "Traceback (most recent call last):\n"
        f'  File "{program}", line 5, in answer\n'
        '    raise RuntimeError("no database")\n'
        "RuntimeError: no database\n"
    )


def test_git_ignores_the_runs(tmp_path: Path) -> None:
    folder = records.create_folder(tmp_path)
    assert (folder / ".gitignore").read_text() == "*\n"
    assert list(tmp_path.iterdir()) == [folder]  # nothing else changes in a folder of the customer


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("../../etc", "1--etc"),
        ("a/b: c?", "1-a-b-c-"),
        ("Größe", "1-Größe"),
        ("x" * 300, "1-" + "x" * 50),
    ],
)
def test_a_test_name_becomes_a_safe_folder_name(tmp_path: Path, name: str, expected: str) -> None:
    expect = config.Expect(answer_contains=[], calls=[], verify=None)
    test = config.Test(
        name, input=None, runs=1, min_passes=1, setup=None, mocks=[], faults=[], expect=expect
    )
    assert records.create_test_folder(tmp_path, 1, test) == tmp_path / expected


def test_no_file_and_no_line_shows_a_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://ada:db-0987654321@localhost/shop")
    folder = run_program("secret_output", tmp_path)
    output = capfd.readouterr()
    texts = [output.out, output.err, *(f.read_text() for f in folder.rglob("run-*"))]
    assert len(texts) == 6  # two runs with two files each
    for text in texts:
        assert "pay-1234" not in text
        assert "db-0987" not in text
    record = json.loads((folder / "1-secret-in-answer/run-1.json").read_text())
    hidden = "<PAYMENT_API_KEY> postgres://ada:<DATABASE_URL>@localhost/shop"
    assert record["answer"] == "x" * 70 + hidden
    assert record["calls"][0]["args"] == {"key": hidden}
    assert record["calls"][0]["result"] == {hidden: hidden}
    assert hidden in (folder / "2-secret-in-error/run-1.log").read_text()


def test_a_failed_environment_setup_shows_no_secret(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    folder = shutil.copytree(PROGRAMS / "secret_output", tmp_path / "secret_output")
    file = folder / "scrimmage.toml"
    file.write_text(file.read_text() + '[environment]\nsetup = "program:fail_in_setup"\n')
    assert cli.main(["test", str(file)]) == 2
    [log] = folder.glob("scrimmage-runs/*/environment-setup.log")
    for text in (capfd.readouterr().err, log.read_text()):
        assert "ValueError: wrong key <PAYMENT_API_KEY>" in text
