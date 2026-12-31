"""Tests of the scrimmage command line, each through main as a user types it."""

import importlib.metadata
import json
import shutil
from pathlib import Path

import jsonschema
import pytest

import config_cases
from scrimmage import cli, validate, versions

PROGRAMS = Path(__file__).parent / "programs"


def copy_program(name: str, tmp_path: Path) -> str:
    """Copy a program that writes files, and return the path of its scrimmage.toml."""
    shutil.copytree(PROGRAMS / name, tmp_path / name)
    return str(tmp_path / name / "scrimmage.toml")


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


def test_test_runs_every_test(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["test", str(PROGRAMS / "text_response/scrimmage.toml")]) == 0
    assert capsys.readouterr().out == (
        "PASS  order-status\nPASS  missing-order-number\n\n2 passed, 0 failed\n"
    )


def test_a_crash_does_not_stop_the_other_tests(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["test", str(PROGRAMS / "agent_error/scrimmage.toml")]) == 1
    assert capsys.readouterr().out == (
        "FAIL  database-error-first-run\n"
        "      Error: RuntimeError: no database\n"
        "FAIL  database-error-second-run\n"
        "      Error: RuntimeError: no database\n"
        "\n0 passed, 2 failed\n"
    )


def test_a_test_that_did_not_reach_the_end_state_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The program says that both rooms are booked, but room 9 does not exist."""
    assert cli.main(["test", copy_program("room_booking", tmp_path)]) == 1
    assert capsys.readouterr().out == (
        "PASS  book-available-room\n"
        "FAIL  book-nonexistent-room\n"
        "      tools:book_room(number=9): expected True, actual False\n"
        "      checks:room_is_booked: expected True, actual False\n"
        "\n1 passed, 1 failed\n"
    )


def test_timeout_after_execution_finds_a_duplicate_charge(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["test", copy_program("payment_retry", tmp_path)]) == 1
    assert capsys.readouterr().out == (
        "PASS  payment-retry-with-status-check\n"
        "FAIL  payment-retry-without-status-check\n"
        "      tools:charge_card: expected 1 call, actual 2 calls\n"
        "      checks:charged_exactly_once: expected True, actual False\n"
        "\n1 passed, 1 failed\n"
    )


def test_a_repeated_test_needs_enough_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["test", copy_program("intermittent_failure", tmp_path)]) == 1
    assert capsys.readouterr().out == (
        "PASS  two-passes-required: 2 of 5 runs passed\n"
        "FAIL  all-passes-required: 2 of 5 runs passed, 5 required\n"
        "      2 runs: Error: TimeoutError: no response from the model\n"
        "      1 run: answer: expected 'shipped', actual 'Please contact support.'\n"
        "\n1 passed, 1 failed\n"
    )


def test_setup_functions_prepare_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a clean database, the second run would find the refund of the first one."""
    assert cli.main(["test", copy_program("order_refund", tmp_path)]) == 0
    assert capsys.readouterr().out == (
        "PASS  refund-existing-order: 3 of 3 runs passed\n"
        "PASS  refund-unknown-order\n"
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
    assert output.err == "[environment] setup: OperationalError: no such table: orders\n"


def test_a_failed_test_setup_is_named_in_the_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = Path(copy_program("order_refund", tmp_path))
    path.write_text(path.read_text().replace('setup = "fixtures:create_tables"', ""))
    assert cli.main(["test", str(path)]) == 1
    error = "OperationalError: no such table: orders"
    assert capsys.readouterr().out == (
        "FAIL  refund-existing-order: 0 of 3 runs passed, 3 required\n"
        f"      3 runs: Error: fixtures:one_order: {error}\n"
        "FAIL  refund-unknown-order\n"
        f"      Error: fixtures:no_orders: {error}\n"
        "\n0 passed, 2 failed\n"
    )


def test_an_error_of_the_agent_does_not_name_the_setup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = Path(copy_program("order_refund", tmp_path))
    path.write_text(path.read_text().replace("program:refund_order", "program:missing"))
    assert cli.main(["test", str(path)]) == 1
    error = "Error: AttributeError: module 'program' has no attribute 'missing'"
    assert f"      3 runs: {error}\n" in capsys.readouterr().out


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
