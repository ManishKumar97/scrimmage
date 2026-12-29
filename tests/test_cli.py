"""Tests of the scrimmage command line, each through main as a user types it."""

import importlib.metadata
import json
from pathlib import Path

import jsonschema
import pytest

import config_cases
from scrimmage import cli, validate, versions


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
    assert output.out == "scrimmage.toml is valid\n\n  tests    3\n"
    assert output.err == ""


def test_check_lists_every_mistake(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text, messages = config_cases.BAD["agent"]
    path = tmp_path / "scrimmage.toml"
    path.write_text(text)
    assert cli.main(["check", str(path)]) == 2
    output = capsys.readouterr()
    assert output.err == "".join(f"scrimmage: {message}\n" for message in messages)
    assert output.out == f"\nmistakes found: {len(messages)}\n"


@pytest.mark.parametrize("words", [[], ["--vers"], ["chek"]])
def test_a_wrong_command_or_a_short_flag_is_refused(words: list[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(words)
    assert stop.value.code == 2
