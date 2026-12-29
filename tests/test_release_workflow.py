"""The release workflow publishes only a checked version, and holds no secret."""

import os
import re
import subprocess
import tomllib
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
PACKAGE = ROOT / "packages" / "scrimmage"

RELEASE_TEXT = (WORKFLOWS / "release.yml").read_text()
RELEASE = yaml.safe_load(RELEASE_TEXT)
JOBS = RELEASE["jobs"]
# The shell commands of each job, in order.
COMMANDS = {
    name: [step["run"] for step in job["steps"] if "run" in step] for name, job in JOBS.items()
}


def steps_using(job: str, action: str) -> list[dict]:
    return [step for step in JOBS[job]["steps"] if step.get("uses", "").startswith(f"{action}@")]


def check_version(folder: Path, version: str, tag: str) -> tuple[subprocess.CompletedProcess, str]:
    """Run the workflow's version step on a package. Return the result and the step's output."""
    (folder / "dist").mkdir()
    with zipfile.ZipFile(folder / "dist" / "scrimmage.whl", "w") as package:
        package.writestr("scrimmage.dist-info/METADATA", f"Version: {version}\n")
    output = folder / "output"
    output.touch()
    (step,) = [step for step in JOBS["build"]["steps"] if step.get("id") == "version"]
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=folder,
        env={"PATH": os.environ["PATH"], "TAG": tag, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
    )
    return result, output.read_text()


def test_only_a_version_tag_starts_a_release() -> None:
    # PyYAML reads the key `on` as True.
    assert RELEASE[True] == {"push": {"tags": ["v*"]}}


def test_only_the_publish_jobs_can_upload_to_an_index() -> None:
    assert RELEASE["permissions"] == {}
    assert {name: job["permissions"] for name, job in JOBS.items()} == {
        "build": {"contents": "read"},
        "check": {},
        "testpypi": {"id-token": "write"},
        "pypi": {"id-token": "write"},
    }


def test_publishing_waits_for_the_checks_and_the_approval() -> None:
    assert JOBS["check"]["needs"] == "build"
    assert set(JOBS["testpypi"]["needs"]) == {"build", "check"}
    assert set(JOBS["pypi"]["needs"]) == {"build", "check", "testpypi"}
    # The pypi environment on GitHub holds the approval.
    assert JOBS["testpypi"]["environment"] == "testpypi"
    assert JOBS["pypi"]["environment"] == "pypi"
    assert "continue-on-error" not in RELEASE_TEXT


def test_a_release_candidate_never_reaches_pypi() -> None:
    assert JOBS["build"]["outputs"] == {"prerelease": "${{ steps.version.outputs.prerelease }}"}
    assert JOBS["pypi"]["if"] == "${{ needs.build.outputs.prerelease == 'false' }}"
    assert "if" not in JOBS["testpypi"]


@pytest.mark.slow
@pytest.mark.parametrize(("version", "prerelease"), [("10.20.30", "false"), ("0.1.0rc12", "true")])
def test_a_final_version_and_a_release_candidate_pass(
    tmp_path: Path, version: str, prerelease: str
) -> None:
    result, output = check_version(tmp_path, version, tag=f"v{version}")
    assert result.returncode == 0, result.stderr
    assert output == f"prerelease={prerelease}\n"


@pytest.mark.slow
@pytest.mark.parametrize(
    ("version", "tag", "message"),
    [
        ("0.1.0", "0.1.0", "bump the version"),
        ("0.1.0", "v0.1.0rc1", "bump the version"),
        # PyPI reads c1 as rc1, but the workflow would take it for a final version.
        ("0.1.0c1", "v0.1.0c1", "is not X.Y.Z"),
        ("0.1.0b1", "v0.1.0b1", "is not X.Y.Z"),
        ("0.1.0-rc1", "v0.1.0-rc1", "is not X.Y.Z"),
        ("0.1.0rc", "v0.1.0rc", "is not X.Y.Z"),
        ("0.1.0.post1", "v0.1.0.post1", "is not X.Y.Z"),
        ("0.1", "v0.1", "is not X.Y.Z"),
    ],
)
def test_a_wrong_tag_or_version_stops_the_release(
    tmp_path: Path, version: str, tag: str, message: str
) -> None:
    result, output = check_version(tmp_path, version, tag)
    assert result.returncode == 1
    assert message in result.stderr
    assert output == ""


def test_the_tagged_commit_must_be_on_main() -> None:
    (checkout,) = steps_using("build", "actions/checkout")
    assert checkout["with"]["fetch-depth"] == 0
    assert 'git merge-base --is-ancestor "$GITHUB_SHA" origin/main' in COMMANDS["build"]


def test_the_build_is_reproducible_and_uses_exact_build_tools() -> None:
    (build,) = [command for command in COMMANDS["build"] if "uv build" in command]
    assert build.splitlines() == [
        'SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"',
        "export SOURCE_DATE_EPOCH",
        "uv build --package scrimmage --build-constraints packages/scrimmage/build-constraints.txt"
        " --require-hashes -o dist",
    ]
    settings = tomllib.loads((PACKAGE / "pyproject.toml").read_text())
    (build_tool,) = settings["build-system"]["requires"]
    assert "==" in build_tool
    assert f"\n{build_tool} " in (PACKAGE / "build-constraints.txt").read_text()


def test_the_package_is_checked_in_a_job_that_cannot_change_it() -> None:
    assert COMMANDS["check"] == ["uvx twine@7.0.0 check --strict dist/*"]
    assert steps_using("check", "actions/download-artifact")
    assert not steps_using("check", "actions/checkout")
    assert "twine" not in str(COMMANDS["build"])


@pytest.mark.parametrize(
    ("job", "inputs"),
    [
        ("testpypi", {"attestations": True, "repository-url": "https://test.pypi.org/legacy/"}),
        ("pypi", {"attestations": True}),
    ],
)
def test_a_publish_job_only_uploads_the_built_files(job: str, inputs: dict[str, object]) -> None:
    assert COMMANDS[job] == []
    assert steps_using(job, "actions/download-artifact")
    (publish,) = steps_using(job, "pypa/gh-action-pypi-publish")
    assert publish["with"] == inputs


def test_the_release_uses_no_secret_and_no_cache() -> None:
    assert not re.search(r"\bsecrets\b|password", RELEASE_TEXT, re.IGNORECASE)
    assert "actions/cache" not in RELEASE_TEXT
    # setup-uv caches unless told not to.
    for job in ("build", "check"):
        (setup,) = steps_using(job, "astral-sh/setup-uv")
        assert setup["with"]["enable-cache"] is False


def test_the_tag_reaches_the_scripts_only_through_the_environment() -> None:
    """A tag name placed inside a script could run commands."""
    assert "${{" not in str(COMMANDS)
    (step,) = [step for step in JOBS["build"]["steps"] if step.get("id") == "version"]
    assert step["env"] == {"TAG": "${{ github.ref_name }}"}


@pytest.mark.parametrize("workflow", sorted(path.name for path in WORKFLOWS.glob("*.yml")))
def test_every_workflow_pins_its_actions_and_keeps_no_credentials(workflow: str) -> None:
    jobs = yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"].values()
    for step in [step for job in jobs for step in job.get("steps", []) if "uses" in step]:
        action, _, commit = step["uses"].partition("@")
        assert re.fullmatch(r"[0-9a-f]{40}", commit), f"{action} needs a full commit id"
        if action == "actions/checkout":
            assert step["with"]["persist-credentials"] is False
