"""Every record, result.json and --json document names the build that wrote it."""

import json
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import cast

import jsonschema
import pytest

from conftest import ACME, FIXED_BUILD, Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import cli, results
from test_schemas import validator

Fake = Callable[..., FakeOpenAI]
pytestmark = pytest.mark.slow  # a run starts the agent
HEX = "0123456789abcdef" * 2 + "01234567"


def summary_lines(result: Result) -> list[dict[str, object]]:
    return [lines[-1] for lines in result.records()]


def test_a_test_run_writes_the_build_in_every_summary_line(
    project: Project, fake_openai: Fake
) -> None:
    result = project.test(fake_openai(ACME))
    assert result.finished
    lines = summary_lines(result)
    assert len(lines) >= 2
    for line in lines:
        assert cast(dict[str, object], line["summary"])["build"] == FIXED_BUILD
        validator("record").validate(line)  # the shipped schema lists it


def test_a_record_from_before_the_field_still_fits_the_schema(
    project: Project, fake_openai: Fake
) -> None:
    """The line a 0.1.0 runner wrote: the same, with no build."""
    (line, *_) = summary_lines(project.test(fake_openai(ACME)))
    cast(dict[str, object], line["summary"]).pop("build")
    validator("record").validate(line)


@pytest.mark.parametrize(
    "bad",
    [
        {"commit": HEX[:12], "dirty": False, "from": "stamp"},
        {"commit": HEX.upper(), "dirty": False, "from": "stamp"},
        {"commit": HEX, "dirty": "no", "from": "stamp"},
        {"commit": HEX, "dirty": False, "from": "elsewhere"},
        {"commit": HEX, "dirty": False},
        {"commit": HEX, "dirty": False, "from": "stamp", "time": "now"},
    ],
)
def test_the_record_schema_takes_only_a_build_that_says_what_it_is(
    project: Project, fake_openai: Fake, bad: dict[str, object]
) -> None:
    (line, *_) = summary_lines(project.test(fake_openai(ACME)))
    summary = cast(dict[str, object], line["summary"])
    for good in (
        {"commit": HEX, "dirty": True, "from": "checkout"},
        {"commit": "f" * 64, "dirty": False, "from": "stamp"},
        {"commit": None, "dirty": None, "from": "none"},
    ):
        summary["build"] = good
        validator("record").validate(line)
    summary["build"] = bad
    with pytest.raises(jsonschema.ValidationError):
        validator("record").validate(line)


def test_the_json_document_and_result_json_carry_the_build(
    project: Project, fake_openai: Fake
) -> None:
    project.monkeypatch.setenv("OPENAI_BASE_URL", fake_openai(ACME).base_url)
    project.monkeypatch.setenv("OPENAI_API_KEY", "test")
    project.capsys.readouterr()
    cli.main(["test", "--json", str(project.toml)])
    doc = json.loads(project.capsys.readouterr().out)
    assert doc["build"] == FIXED_BUILD
    (written,) = (project.root / "scrimmage-runs").glob(f"*/{results.RESULT_FILE}")
    assert json.loads(written.read_text())["build"] == FIXED_BUILD


@pytest.mark.parametrize("command", ["check", "record", "init"])
def test_every_command_carries_the_build(
    project: Project, command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    target = str(project.toml) if command != "init" else str(tmp_path / "fresh")
    cli.main([command, "--json", target])
    doc = json.loads(project.capsys.readouterr().out)
    assert doc["command"] == command
    assert doc["build"] == FIXED_BUILD
    jsonschema.Draft202012Validator(json.loads(_cli_schema())).validate(doc)


def test_a_document_from_before_the_field_fits_the_open_schema(project: Project) -> None:
    cli.main(["check", "--json", str(project.toml)])
    doc = json.loads(project.capsys.readouterr().out)
    del doc["build"]
    jsonschema.Draft202012Validator(json.loads(_cli_schema())).validate(doc)
    doc["build"] = {"commit": None, "dirty": None, "from": "a later release's value"}
    jsonschema.Draft202012Validator(json.loads(_cli_schema())).validate(doc)
    doc["build"] = {"commit": "abc", "dirty": None, "from": "none"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(json.loads(_cli_schema())).validate(doc)


def _cli_schema() -> str:
    return resources.files("scrimmage").joinpath("schemas/cli.v1.json").read_text("utf-8")
