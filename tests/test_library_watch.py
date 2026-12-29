"""The daily jobs that test Scrimmage with new releases of the libraries it patches."""

import importlib.util
import re
import shlex
from datetime import datetime
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.version import Version

import tested_ranges

ROOT = Path(__file__).parent.parent
RANGE_TEST = "tests/test_tested_range.py"
# These send through httpx, so they have no tested range of their own.
THROUGH_HTTPX = {"openai", "anthropic", "langchain-openai", "langgraph"}
LIBRARIES = {*tested_ranges.ranges(), *THROUGH_HTTPX}


def load_workflow(name: str) -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())


def load_tool(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


NEWEST = load_workflow("newest.yml")
NEXT = load_workflow("next-releases.yml")
next_releases = load_tool("next_releases")


def commands(job: dict) -> list[str]:
    return [step["run"] for step in job["steps"] if "run" in step]


def test_the_newest_job_runs_every_day_and_in_ci() -> None:
    # PyYAML reads the key `on` as True.
    assert set(NEWEST[True]) == {"workflow_call", "schedule", "workflow_dispatch"}
    assert load_workflow("ci.yml")["jobs"]["newest"]["uses"] == "./.github/workflows/newest.yml"


def test_the_newest_job_upgrades_every_library_and_runs_every_gate_test() -> None:
    _, upgrade, gate_tests = commands(NEWEST["jobs"]["newest"])
    install, libraries = upgrade.splitlines()[0].split(" --upgrade ")
    assert install == "uv pip install"
    assert {Requirement(library).name for library in shlex.split(libraries)} >= LIBRARIES
    assert gate_tests == "uv run --no-sync pytest $(python3 tools/gate_tests.py)"


def test_the_next_job_tests_each_library_alone() -> None:
    assert set(next_releases.LIBRARIES) >= LIBRARIES
    job = NEXT["jobs"]["next"]
    assert job["strategy"]["fail-fast"] is False
    assert job["strategy"]["matrix"]["leg"] == "${{ fromJSON(needs.legs.outputs.matrix) }}"
    _, install, gate_tests = commands(job)
    assert "uv pip install -r leg-requirements.txt\nuv pip freeze" in install
    command = "pytest $(python3 tools/gate_tests.py --without-range)"
    assert gate_tests == f"uv run --no-sync {command}"
    assert command in (ROOT / "RELEASING.md").read_text()


def test_the_next_job_blocks_no_pull_request_and_can_change_nothing() -> None:
    assert set(NEXT[True]) == {"schedule", "workflow_dispatch"}
    assert NEXT["permissions"] == {"contents": "read"}
    assert not [name for name, job in NEXT["jobs"].items() if "permissions" in job]


@pytest.mark.parametrize("workflow", ["next-releases.yml", "pages.yml"])
def test_code_from_other_projects_cannot_reach_the_docs_site_through_a_cache(workflow: str) -> None:
    steps = [step for job in load_workflow(workflow)["jobs"].values() for step in job["steps"]]
    actions = [(step["uses"].split("@")[0], step.get("with")) for step in steps if "uses" in step]
    setups = [inputs for action, inputs in actions if action == "astral-sh/setup-uv"]
    assert setups
    assert all(inputs["enable-cache"] is False for inputs in setups)
    shared = ("actions/cache", "actions/upload-artifact", "actions/download-artifact")
    assert not [action for action, _ in actions if action.startswith(shared)]


def test_the_gate_list_names_real_files_and_can_leave_out_the_range_check(
    capsys: pytest.CaptureFixture[str],
) -> None:
    gate_tests = load_tool("gate_tests")
    assert gate_tests.main([]) == 0
    every_test = capsys.readouterr().out.split()
    assert every_test == (ROOT / "tools" / "gate-tests.txt").read_text().split()
    assert len(every_test) == len(set(every_test))
    assert all((ROOT / path).is_file() for path in every_test)

    assert gate_tests.main(["--without-range"]) == 0
    without_range = capsys.readouterr().out.split()
    assert RANGE_TEST in every_test
    assert without_range == [path for path in every_test if path != RANGE_TEST]


def releases(uploads: dict[str, str]) -> list:
    """Releases as PyPI lists them, from version to upload date."""
    return [
        next_releases.Release(Version(version), datetime.fromisoformat(f"{day}T00:00+00:00"))
        for version, day in uploads.items()
    ]


@pytest.mark.parametrize(
    ("uploads", "expected"),
    [
        pytest.param(
            {"0.29.0": "2026-11-26", "1.0.dev6": "2026-08-31"}, None, id="old and left behind"
        ),
        pytest.param(
            {"1.0.0rc3": "2026-11-01", "3.60.0": "2026-10-20"}, None, id="below the stable release"
        ),
        pytest.param(
            {"0.29.0": "2026-01-01", "1.0.dev7": "2026-02-01"}, "1.0.dev7", id="after the stable"
        ),
        pytest.param(
            {"2.4.0rc1": "2026-11-10", "2.3.1": "2026-11-20"}, "2.4.0rc1", id="recent, then a patch"
        ),
        pytest.param({"0.1.0b2": "2026-01-01"}, "0.1.0b2", id="no stable release yet"),
    ],
)
def test_a_pre_release_is_tested_only_while_it_is_ahead(
    uploads: dict[str, str], expected: str | None
) -> None:
    now = datetime.fromisoformat("2026-11-28T00:00+00:00")
    found = next_releases.next_prerelease(releases(uploads), now)
    assert (found and str(found.version)) == expected


def test_each_library_is_tested_from_its_default_branch_and_its_pre_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commit = "a" * 40
    monkeypatch.setattr(next_releases, "head", lambda repo: ("main", commit))

    monkeypatch.setattr(next_releases, "releases", lambda name: releases({"1.0": "2026-01-01"}))
    (branch,) = next_releases.legs("langchain-openai")
    repository = f"git+https://github.com/langchain-ai/langchain@{commit}"
    assert branch["library"] == "langchain-openai"
    assert branch["source"] == f"branch main of langchain-ai/langchain at commit {commit}"
    assert branch["requirements"].splitlines() == [
        f"langchain-openai @ {repository}#subdirectory=libs/partners/openai",
        f"langchain-core @ {repository}#subdirectory=libs/core",
    ]

    uploads = {"1.0": "2026-01-01", "2.0b1": "2026-02-01"}
    monkeypatch.setattr(next_releases, "releases", lambda name: releases(uploads))
    branch, pre_release = next_releases.legs("httpx")
    assert branch["requirements"] == f"httpx @ git+https://github.com/encode/httpx@{commit}"
    assert pre_release["name"] == "httpx, pre-release 2.0b1"
    assert pre_release["requirements"] == "httpx==2.0b1"


def test_the_docs_list_every_tested_version() -> None:
    text = (ROOT / "docs" / "limits" / "calls.md").read_text()
    table = text.split("\n## Tested versions\n")[1].split("\n## ")[0]
    rows = re.findall(r"^\| (\S+) +\| (\d\S*) +\| (\d\S*) +\|$", table, re.MULTILINE)
    assert sorted(rows) == sorted(
        (library, ".".join(map(str, oldest)), ".".join(map(str, newest)))
        for library, (oldest, newest) in tested_ranges.ranges().items()
    )
