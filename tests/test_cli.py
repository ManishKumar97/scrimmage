"""Tests of the scrimmage command line, each through main as a user types it."""

import importlib.metadata
import json
import shutil
from pathlib import Path

import jsonschema
import pytest

import config_cases
from scrimmage import cli, records, validate, versions

PROGRAMS = Path(__file__).parent / "programs"


def copy_program(name: str, tmp_path: Path) -> str:
    """Copy a program that writes files, and return the path of its scrimmage.toml."""
    shutil.copytree(PROGRAMS / name, tmp_path / name)
    return str(tmp_path / name / "scrimmage.toml")


def read_results(capsys: pytest.CaptureFixture[str]) -> str:
    """Return what was printed, without the last line, which names the folder of the runs."""
    results, details = capsys.readouterr().out.rsplit("Details: ", 1)
    assert Path(details.strip()).is_dir()
    return results


def test_version_prints_the_installed_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["--version"])
    assert stop.value.code == 0
    version = importlib.metadata.version("scrimmage")
    assert capsys.readouterr().out == f"scrimmage {version}\n"


def test_the_version_is_unknown_when_scrimmage_is_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_package(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", no_package)
    # installed keeps its first answer, so call the function behind the cache.
    assert versions.installed.__wrapped__() == "unknown"


def test_schema_prints_a_valid_json_schema(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["schema"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == validate.load_schema()
    jsonschema.Draft202012Validator.check_schema(printed)


def test_check_says_that_a_good_file_is_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "scrimmage.toml").write_text(config_cases.GOOD)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["check"]) == 0
    output = capsys.readouterr()
    assert output.out == "scrimmage.toml is valid, tests: 4\n"
    assert output.err == ""


def test_test_runs_every_test(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["test", copy_program("text_response", tmp_path)]) == 0
    assert read_results(capsys) == (
        "PASS order-status\nPASS missing-order-number\n\n2 passed, 0 failed\n"
    )


def test_a_crash_does_not_stop_the_other_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["test", copy_program("agent_error", tmp_path)]) == 1
    assert read_results(capsys) == (
        "FAIL database-error-first-run RuntimeError: no database\n"
        "FAIL database-error-second-run RuntimeError: no database\n"
        "\n0 passed, 2 failed\n"
    )


def test_a_test_that_did_not_reach_the_end_state_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The program says that both rooms are booked, but room 9 does not exist."""
    assert cli.main(["test", copy_program("room_booking", tmp_path)]) == 1
    assert read_results(capsys) == (
        "PASS book-available-room\n"
        "FAIL book-nonexistent-room\n"
        "     tools:book_room(number=9): expected True, actual False\n"
        "     checks:room_is_booked: expected True, actual False\n"
        "\n1 passed, 1 failed\n"
    )


def test_timeout_after_execution_finds_a_duplicate_charge(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["test", copy_program("payment_retry", tmp_path)]) == 1
    assert read_results(capsys) == (
        "PASS payment-retry-with-status-check\n"
        "FAIL payment-retry-without-status-check\n"
        "     tools:charge_card: expected 1 call, actual 2 calls\n"
        "     checks:charged_exactly_once: expected True, actual False\n"
        "\n1 passed, 1 failed\n"
    )


def test_a_repeated_test_needs_enough_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["test", copy_program("intermittent_failure", tmp_path)]) == 1
    assert read_results(capsys) == (
        "PASS two-passes-required 2 of 5 runs passed\n"
        "FAIL all-passes-required 2 of 5 runs passed, 5 required\n"
        "     2 runs (2, 3): TimeoutError: no response from the model\n"
        "     1 run (4): answer: expected 'shipped', actual 'Please contact support.'\n"
        "\n1 passed, 1 failed\n"
    )


def test_setup_functions_prepare_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a clean database, the second run would find the refund of the first one."""
    assert cli.main(["test", copy_program("order_refund", tmp_path)]) == 0
    assert read_results(capsys) == (
        "PASS refund-existing-order 3 of 3 runs passed\n"
        "PASS refund-unknown-order\n"
        "\n2 passed, 0 failed\n"
    )


def test_a_failed_environment_setup_runs_no_test(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = Path(copy_program("order_refund", tmp_path))
    path.write_text(path.read_text().replace("fixtures:create_tables", "fixtures:one_order"))
    assert cli.main(["test", str(path)]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    message, log_file = output.err.split("\n\nDetails: ")
    assert message == "[environment] setup: OperationalError: no such table: orders"
    assert "Traceback" in Path(log_file.strip()).read_text()


def test_a_failed_test_setup_is_named_in_the_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = Path(copy_program("order_refund", tmp_path))
    path.write_text(path.read_text().replace('setup = "fixtures:create_tables"', ""))
    assert cli.main(["test", str(path)]) == 1
    error = "OperationalError: no such table: orders"
    assert read_results(capsys) == (
        "FAIL refund-existing-order 0 of 3 runs passed, 3 required\n"
        f"     3 runs (1, 2, 3): fixtures:one_order: {error}\n"
        f"FAIL refund-unknown-order fixtures:no_orders: {error}\n"
        "\n0 passed, 2 failed\n"
    )


def test_an_error_of_the_agent_does_not_name_the_setup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = Path(copy_program("order_refund", tmp_path))
    path.write_text(path.read_text().replace("program:refund_order", "program:missing"))
    assert cli.main(["test", str(path)]) == 1
    error = "AttributeError: module 'program' has no attribute 'missing'"
    assert f"     3 runs (1, 2, 3): {error}\n" in read_results(capsys)


def test_a_long_list_of_failed_runs_is_cut_off() -> None:
    assert cli.format_runs([4]) == "1 run (4)"
    assert cli.format_runs([1, 2, 3, 4, 5]) == "5 runs (1, 2, 3, 4, 5)"
    assert cli.format_runs([1, 2, 3, 4, 5, 6, 9]) == "7 runs (1, 2, 3, 4, 5, ...)"


def test_the_screen_shows_only_the_first_line_of_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = Path(copy_program("agent_error", tmp_path))
    program = path.parent / "program.py"
    program.write_text(program.read_text().replace("no database", "no database\\nline two"))
    monkeypatch.chdir(path.parent)
    assert cli.main(["test"]) == 1
    output = capsys.readouterr().out
    assert output.startswith("FAIL database-error-first-run RuntimeError: no database\nFAIL ")
    assert "\nDetails: scrimmage-runs/2" in output
    [folder] = Path("scrimmage-runs").iterdir()
    [run] = records.read_runs(folder)["database-error-first-run"]
    assert run.span.error == "RuntimeError: no database\nline two"


def test_a_long_failure_is_cut_off() -> None:
    assert cli.shorten_failure("x" * 200) == "x" * 200
    assert cli.shorten_failure("x" * 201) == "x" * 200 + "..."


@pytest.mark.parametrize("command", ["check", "test"])
def test_a_file_with_mistakes_is_not_run(
    command: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text, messages = config_cases.BAD["agent"]
    path = tmp_path / "scrimmage.toml"
    path.write_text(text)
    assert cli.main([command, str(path)]) == 2
    output = capsys.readouterr()
    assert output.err == "".join(f"{message}\n" for message in messages)
    assert output.out == f"\nmistakes found: {len(messages)}\n"


@pytest.mark.parametrize("words", [[], ["--vers"], ["chek"]])
def test_a_wrong_command_or_a_short_flag_is_refused(words: list[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(words)
    assert stop.value.code == 2
