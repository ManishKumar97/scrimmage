"""scrimmage.build: the build a process runs, read from a stamp, from a checkout, or not at all."""

import ast
import json
import os
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scrimmage import build

# Most of these start git, and the conftest wants such a test marked.
pytestmark = [pytest.mark.slow, pytest.mark.real_build]

HEAD = "a" * 40
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def package(root: Path) -> Path:
    """A checkout's layout: packages/scrimmage/{pyproject.toml, src/scrimmage}."""
    folder = root / "src" / "scrimmage"
    folder.mkdir(parents=True)
    (folder / "__init__.py").write_text("")
    (root / "pyproject.toml").write_text("[project]\nname = 'scrimmage'\n")
    (root / "README.md").write_text("r\n")
    return folder


def repo(top: Path) -> tuple[Path, Path]:
    """A git repository holding a package one folder down; returns (package root, folder)."""
    root = top / "packages" / "scrimmage"
    folder = package(root)
    (top / ".gitignore").write_text("__pycache__/\n")
    subprocess.run(["git", "init", "-q"], cwd=top, check=True)
    subprocess.run([*GIT, "add", "-A"], cwd=top, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "m"], cwd=top, check=True)
    return root, folder


def head(top: Path) -> str:
    done = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=top, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def fake_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    """A `git` first on PATH that runs body, a shell script; returns the log of its calls."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "git.log"
    script = bin_dir / "git"
    script.write_text(f'#!/bin/sh\necho "$@" >> {log}\nenv >> {log}.env\n{body}\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return log


@pytest.mark.parametrize(
    "stamp",
    [
        {"commit": HEAD, "dirty": False},
        {"commit": HEAD, "dirty": True},
        {"commit": "b" * 64, "dirty": False},
        {"commit": None, "dirty": None},
    ],
)
def test_a_stamp_is_read_as_it_is_and_git_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stamp: dict[str, object]
) -> None:
    """The wheel from PyPI, a wheel or sdist built locally, a pip install from git, and a source
    tree with no git all carry a stamp: the same row of the contract's table."""
    folder = tmp_path / "venv" / "site-packages" / "scrimmage"  # an installed wheel
    folder.mkdir(parents=True)
    (folder / build.STAMP).write_text(json.dumps(stamp) + "\n")
    log = fake_git(tmp_path, monkeypatch, "echo run >&2; exit 1")
    assert build.read(folder) == {**stamp, "from": "stamp"}
    assert not log.exists()


def test_an_unpacked_sdist_is_believed_and_git_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "scrimmage-0.1.0"
    folder = package(root)
    (root / "PKG-INFO").write_text("Metadata-Version: 2.4\n")
    (folder / build.STAMP).write_text(json.dumps({"commit": HEAD, "dirty": False}) + "\n")
    log = fake_git(tmp_path, monkeypatch, "exit 1")
    assert build.read(folder) == {"commit": HEAD, "dirty": False, "from": "stamp"}
    assert not log.exists()


def test_a_stamp_file_in_a_checkout_is_ignored_and_git_is_read(tmp_path: Path) -> None:
    """Anyone can put a file there; an untracked one must not print a made-up commit as clean."""
    _, folder = repo(tmp_path)
    (folder / build.STAMP).write_text(json.dumps({"commit": "f" * 40, "dirty": False}) + "\n")
    found = build.read(folder)
    assert found["commit"] == head(tmp_path) != "f" * 40
    assert found["from"] == "checkout" and found["dirty"] is True  # the stray file is dirt


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"commit": "abc", "dirty": false}',
        '{"commit": null, "dirty": "no"}',
        '{"commit": null}',
        '{"commit": null, "dirty": null, "time": 1}',
    ],
)
def test_a_stamp_that_is_not_one_is_not_believed(tmp_path: Path, text: str) -> None:
    folder = tmp_path / "site-packages" / "scrimmage"
    folder.mkdir(parents=True)
    (folder / build.STAMP).write_text(text)
    assert build.read(folder) == {"commit": None, "dirty": None, "from": "none"}


def test_an_editable_checkout_is_read_at_the_commit_and_dirty_means_what_the_sdist_holds(
    tmp_path: Path,
) -> None:
    root, folder = repo(tmp_path)
    now = head(tmp_path)
    assert build.read(folder) == {"commit": now, "dirty": False, "from": "checkout"}
    # A file outside the package, a test, and an ignored __pycache__ are not dirt.
    (tmp_path / "notes.txt").write_text("outside the package\n")
    (root / "tests").mkdir()
    (root / "tests" / "t.py").write_text("x\n")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "x.pyc").write_bytes(b"x")
    assert build.read(folder) == {"commit": now, "dirty": False, "from": "checkout"}
    (folder / "extra.py").write_text("X = 1\n")
    assert build.read(folder)["dirty"] is True
    (folder / "extra.py").unlink()
    (folder / "__init__.py").write_text("# edited\n")
    assert build.read(folder)["dirty"] is True


def test_the_git_it_runs_has_a_fixed_argument_list_and_no_inherited_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, folder = repo(tmp_path)
    log = fake_git(tmp_path, monkeypatch, 'case "$*" in *rev-parse*) echo ' + HEAD + ";; esac")
    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    monkeypatch.setenv("GIT_WORK_TREE", "/elsewhere")
    assert build.read(folder) == {"commit": HEAD, "dirty": False, "from": "checkout"}
    calls = log.read_text().splitlines()
    prefix = f"-c core.fsmonitor=false --no-optional-locks -C {root}"
    assert calls == [
        f"{prefix} ls-files --error-unmatch pyproject.toml",
        f"{prefix} rev-parse HEAD",
        f"{prefix} status --porcelain --untracked-files=all -- " + " ".join(build.INPUTS),
    ]
    assert "GIT_" not in Path(f"{log}.env").read_text()


def test_a_missing_git_gives_null_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, folder = repo(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert build.read(folder) == {"commit": None, "dirty": None, "from": "checkout"}


def test_a_git_that_fails_gives_null(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, folder = repo(tmp_path)
    fake_git(tmp_path, monkeypatch, "exit 128")
    assert build.read(folder) == {"commit": None, "dirty": None, "from": "checkout"}


def test_a_git_that_hangs_is_cut_at_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, folder = repo(tmp_path)
    fake_git(tmp_path, monkeypatch, "exec sleep 30")
    monkeypatch.setattr(build, "SECONDS", 0.3)
    started = time.monotonic()
    assert build.read(folder) == {"commit": None, "dirty": None, "from": "checkout"}
    assert time.monotonic() - started < 5


def test_a_package_in_an_unrelated_repository_does_not_borrow_its_commit(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "README").write_text("another project\n")
    subprocess.run([*GIT, "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "m"], cwd=tmp_path, check=True)
    folder = package(tmp_path / "vendor" / "scrimmage")  # in that repository's tree, untracked
    assert build.read(folder) == {"commit": None, "dirty": None, "from": "checkout"}


def test_a_copied_source_folder_has_no_build(tmp_path: Path) -> None:
    folder = tmp_path / "libs" / "scrimmage"
    folder.mkdir(parents=True)
    assert build.read(folder) == {"commit": None, "dirty": None, "from": "none"}


def test_parallel_callers_run_the_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def read(folder: Path) -> build.Build:
        calls.append(1)
        time.sleep(0.2)  # long enough that every thread is waiting when the first one is in
        return {"commit": HEAD, "dirty": False, "from": "checkout"}

    build._current.cache_clear()
    monkeypatch.setattr(build, "read", read)
    try:
        with ThreadPoolExecutor(16) as pool:
            found = list(pool.map(lambda _: build.current(), range(16)))
    finally:
        build._current.cache_clear()
    assert len(calls) == 1
    assert all(f == found[0] for f in found)


def test_current_is_read_once_and_is_a_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {"commit": HEAD, "dirty": False, "from": "stamp"}
    calls: list[Path] = []

    def read(folder: Path) -> build.Build:
        calls.append(folder)
        return seen

    build._current.cache_clear()
    monkeypatch.setattr(build, "read", read)
    try:
        first = build.current()
        first["dirty"] = True
        assert build.current() == seen
        assert len(calls) == 1
    finally:
        build._current.cache_clear()


def test_describe_names_the_commit_and_never_calls_unknown_clean() -> None:
    assert build.describe({"commit": HEAD, "dirty": False, "from": "stamp"}) == (
        f"(commit {HEAD[:12]}, clean)"
    )
    assert build.describe({"commit": HEAD, "dirty": True, "from": "checkout"}) == (
        f"(commit {HEAD[:12]}, dirty)"
    )
    assert build.describe({"commit": HEAD, "dirty": None, "from": "checkout"}) == (
        f"(commit {HEAD[:12]})"
    )
    assert build.describe({"commit": None, "dirty": None, "from": "none"}) == "(commit unknown)"


def test_the_build_hook_and_the_runtime_read_the_same_inputs() -> None:
    path = Path(__file__).parents[1] / "packages" / "scrimmage" / "hatch_build.py"
    found = {
        node.targets[0].id: ast.literal_eval(node.value)  # type: ignore[attr-defined]
        for node in ast.parse(path.read_text()).body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant | ast.List)
    }
    assert found["INPUTS"] == build.INPUTS
    assert found["STAMP"] == build.STAMP
