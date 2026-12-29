"""Our merge check runs the tests on a real cluster only when a change can affect them."""

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "tools" / "kind_needed.py"
WORKFLOW = ROOT / ".github" / "workflows" / "kind.yml"

spec = importlib.util.spec_from_file_location("kind_needed", SCRIPT)
assert spec and spec.loader
kind_needed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kind_needed)


def test_only_a_change_the_cluster_tests_use_needs_them() -> None:
    needed = [
        "tests/k8s/cluster.py",
        "tests/k8s/manifests/agent.yaml",
        "docs/agents/kubernetes.md",
        "docs/agents/kubernetes-secrets.md",
        "images/runner/Dockerfile",
        "tests/compose/harness.py",
        "tests/conftest.py",
        "tests/example/acme/service.py",
        "tests/fakes/openai_server.py",
        "tests/fixtures/openai/chat.json",
    ]
    not_needed = [
        "README.md",
        "docs/agents/docker.md",
        "images/README.md",
        "packages/scrimmage/src/scrimmage/runner.py",
        "tests/compose/check_junit.py",
        "tests/k8s_notes.md",
        "tests/test_docs.py",
    ]
    assert kind_needed.needed([*not_needed, *needed]) == needed


def test_a_change_to_any_cluster_test_file_needs_them() -> None:
    marked = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "tests").rglob("*.py")
        if re.search(r"\bpytest\.mark\.kind\b", path.read_text())
    ]
    assert marked
    assert kind_needed.needed(marked) == marked


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def run_script(repo: Path, base: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, SCRIPT, base], cwd=repo, capture_output=True, text=True)


@pytest.mark.slow
def test_the_script_reads_the_branch_diff_and_exits_by_it(tmp_path: Path) -> None:
    git(tmp_path, "init", "-b", "main")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    git(tmp_path, "config", "user.name", "test")
    cluster_file = tmp_path / "tests" / "k8s" / "cluster.py"
    cluster_file.parent.mkdir(parents=True)
    cluster_file.write_text("x = 1\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    git(tmp_path, "switch", "-c", "branch")
    (tmp_path / "runner.py").write_text("y = 1\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "change the product only")
    result = run_script(tmp_path, "main")
    assert (result.returncode, result.stdout) == (1, "")

    # A file that moved out of the folder still counts.
    git(tmp_path, "mv", "tests/k8s/cluster.py", "cluster.py")
    git(tmp_path, "commit", "-m", "move the cluster file")
    result = run_script(tmp_path, "main")
    assert (result.returncode, result.stdout) == (0, "tests/k8s/cluster.py\n")

    result = run_script(tmp_path, "no-such-base")
    assert (result.returncode, result.stdout) == (2, "")
    assert "no-such-base" in result.stderr


def workflow_triggers() -> dict[str, Any]:
    # BaseLoader keeps the key `on` as text, which YAML would otherwise read as true.
    return yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)["on"]


def test_the_workflow_starts_for_the_same_files_as_the_script() -> None:
    folders = {f"{prefix}**" for prefix in kind_needed.PREFIXES if prefix.endswith("/")}
    names = {f"{prefix}*.py" for prefix in kind_needed.PREFIXES if not prefix.endswith("/")}
    own_files = {".github/workflows/kind.yml", "tools/kind_needed.py"}
    expected = folders | names | set(kind_needed.FILES) | own_files
    assert set(workflow_triggers()["pull_request"]["paths"]) == expected


def test_the_workflow_also_runs_weekly_and_by_hand_but_not_on_push() -> None:
    triggers = workflow_triggers()
    assert set(triggers) == {"schedule", "workflow_dispatch", "pull_request"}
    (schedule,) = triggers["schedule"]
    assert re.fullmatch(r"\d+ \d+ \* \* [0-7]", schedule["cron"])
