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
from scrimmage import build, cli, results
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


@pytest.mark.real_build
def test_the_build_is_read_when_the_command_starts_and_every_line_keeps_it(
    project: Project, fake_openai: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A commit or an edit made while the command runs is not the build that ran it: each read
    after the first would name another commit here."""
    reads: list[int] = []

    def read(folder: Path) -> build.Build:
        reads.append(1)
        return {"commit": f"{len(reads):040x}", "dirty": False, "from": "checkout"}

    at_the_start: list[int] = []
    run_test = cli.run_test

    def watching(*args: object) -> int:
        at_the_start.append(len(reads))  # how many reads had happened when the test began
        return run_test(*args)  # type: ignore[arg-type]

    build._current.cache_clear()
    monkeypatch.setattr(build, "read", read)
    monkeypatch.setattr(cli, "run_test", watching)
    monkeypatch.setenv("OPENAI_BASE_URL", fake_openai(ACME).base_url)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    project.capsys.readouterr()
    try:
        cli.main(["test", "--json", str(project.toml)])
    finally:
        build._current.cache_clear()
    doc = json.loads(project.capsys.readouterr().out)
    first = {"commit": f"{1:040x}", "dirty": False, "from": "checkout"}
    assert doc["build"] == first
    runs = sorted((project.root / "scrimmage-runs").glob("*/*.jsonl"))
    summaries = [json.loads(f.read_text().splitlines()[-1])["summary"]["build"] for f in runs]
    assert len(summaries) >= 2 and all(s == first for s in summaries)
    (written,) = (project.root / "scrimmage-runs").glob(f"*/{results.RESULT_FILE}")
    assert json.loads(written.read_text())["build"] == first
    assert at_the_start == [1] and len(reads) == 1


def test_a_real_summary_line_from_before_the_field_fits_the_schema() -> None:
    """A line a runner wrote before `build` existed, from a real run of an outside agent: it
    still validates, and the same line with a build does too."""
    path = Path(__file__).parent / "fixtures" / "record_summary_before_build.jsonl"
    line = json.loads(path.read_text())
    assert "build" not in line["summary"]
    validator("record").validate(line)
    line["summary"]["build"] = {"commit": HEX, "dirty": False, "from": "stamp"}
    validator("record").validate(line)
