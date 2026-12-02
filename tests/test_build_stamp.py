"""The build hook stamps the commit into the sdist and the wheel, and only from a real checkout."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from test_release_workflow import run_stamp_step

pytestmark = pytest.mark.slow

ROOT = Path(__file__).parents[1]
PACKAGE = ROOT / "packages" / "scrimmage"
CONSTRAINTS = PACKAGE / "build-constraints.txt"
EPOCH = "1700000000"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, env=env, timeout=300)
    assert done.returncode == 0, (command, done.stdout, done.stderr)
    return done.stdout


def commit_all(repo: Path, message: str = "m") -> str:
    run([*GIT, "add", "-A"], repo)
    run([*GIT, "commit", "-q", "-m", message], repo)
    return run(["git", "rev-parse", "HEAD"], repo).strip()


def copy_package(into: Path) -> Path:
    """The package as the checkout holds it now, committed or not, and nothing built."""
    package = into / "packages" / "scrimmage"
    shutil.copytree(
        PACKAGE,
        package,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".venv", "dist", "build"),
    )
    return package


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A clean repository holding the package, with one commit."""
    folder = tmp_path_factory.mktemp("repo")
    run(["git", "init", "-q"], folder)
    copy_package(folder)
    shutil.copy(ROOT / ".gitignore", folder / ".gitignore")
    (folder / "notes.txt").write_text("a doc outside the package\n")
    commit_all(folder)
    return folder


def build(package: Path, out: Path, epoch: str = EPOCH) -> tuple[Path, Path]:
    """What release.yml runs, on a package folder: one sdist and one wheel."""
    env = {**os.environ, "SOURCE_DATE_EPOCH": epoch}
    run(
        [
            *("uv", "build", str(package), "--build-constraints", str(CONSTRAINTS)),
            *("--require-hashes", "-o", str(out)),
        ],
        package,
        env,
    )
    (sdist,) = out.glob("*.tar.gz")
    (wheel,) = out.glob("*.whl")
    return sdist, wheel


def stamps(sdist: Path, wheel: Path) -> tuple[dict[str, object], dict[str, object]]:
    with tarfile.open(sdist) as tar:
        member = next(m for m in tar.getmembers() if m.name.endswith("src/scrimmage/_build.json"))
        data = tar.extractfile(member)
        assert data is not None
        from_sdist = json.loads(data.read())
    with zipfile.ZipFile(wheel) as zipped:
        from_wheel = json.loads(zipped.read("scrimmage/_build.json"))
    return from_sdist, from_wheel


def test_a_clean_checkout_stamps_its_commit_and_the_tree_is_not_written(
    repo: Path, tmp_path: Path
) -> None:
    head = run(["git", "rev-parse", "HEAD"], repo).strip()
    # An untracked file outside the package, and a stray __pycache__ inside it, are not dirt.
    (repo / "scratch.txt").write_text("x\n")
    pycache = repo / "packages" / "scrimmage" / "src" / "scrimmage" / "__pycache__"
    pycache.mkdir()
    (pycache / "x.pyc").write_bytes(b"x")
    try:
        sdist, wheel = build(repo / "packages" / "scrimmage", tmp_path / "dist")
        assert stamps(sdist, wheel) == ({"commit": head, "dirty": False},) * 2
        assert run(["git", "status", "--porcelain"], repo).strip() == "?? scratch.txt"
    finally:
        (repo / "scratch.txt").unlink()
        shutil.rmtree(pycache)


@pytest.mark.parametrize(
    "edit",
    ["modify a source file", "add a source file", "modify pyproject", "stage a change"],
)
def test_a_change_to_what_the_sdist_holds_makes_the_stamp_dirty(
    repo: Path, tmp_path: Path, edit: str
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(repo, copy)
    head = run(["git", "rev-parse", "HEAD"], copy).strip()
    package = copy / "packages" / "scrimmage"
    source = package / "src" / "scrimmage"
    if edit == "modify a source file":
        (source / "versions.py").write_text((source / "versions.py").read_text() + "\n# x\n")
    elif edit == "add a source file":
        (source / "extra.py").write_text("X = 1\n")
    elif edit == "modify pyproject":
        (package / "pyproject.toml").write_text((package / "pyproject.toml").read_text() + "\n")
    else:
        (source / "versions.py").write_text((source / "versions.py").read_text() + "\n# x\n")
        run(["git", "add", "-A"], copy)
    sdist, wheel = build(package, tmp_path / "dist")
    assert stamps(sdist, wheel) == ({"commit": head, "dirty": True},) * 2


def archive(repo: Path, into: Path) -> Path:
    """`git archive` output: the package with no .git, as a Download ZIP gives it."""
    into.mkdir()
    data = subprocess.run(
        ["git", "archive", "HEAD", "packages/scrimmage"], cwd=repo, capture_output=True, check=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(into, filter="data")
    return into / "packages" / "scrimmage"


def test_a_source_tree_with_no_git_builds_with_an_unknown_stamp(repo: Path, tmp_path: Path) -> None:
    package = archive(repo, tmp_path / "zip")
    sdist, wheel = build(package, tmp_path / "dist")
    assert stamps(sdist, wheel) == ({"commit": None, "dirty": None},) * 2


def test_a_folder_inside_an_unrelated_repository_does_not_borrow_its_commit(
    repo: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    run(["git", "init", "-q"], other)
    (other / "README").write_text("an unrelated project\n")
    commit_all(other)
    package = archive(repo, other / "vendor")
    sdist, wheel = build(package, tmp_path / "dist")
    assert stamps(sdist, wheel) == ({"commit": None, "dirty": None},) * 2


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_two_clean_builds_of_one_commit_are_byte_identical(repo: Path, tmp_path: Path) -> None:
    """From two clones in different folders, with the same SOURCE_DATE_EPOCH: nothing in the
    stamp, a path or a time, may differ."""
    hashes = []
    for name in ("one", "two"):
        clone = tmp_path / name / "deeper"
        run(["git", "clone", "-q", str(repo), str(clone)], tmp_path)
        sdist, wheel = build(clone / "packages" / "scrimmage", tmp_path / name / "dist")
        hashes.append((sha256(sdist), sha256(wheel)))
    assert hashes[0] == hashes[1]


def test_the_release_check_passes_a_real_clean_build_and_refuses_a_real_dirty_one(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step release.yml runs after the build, on real artefacts: clean passes, one source
    file changed fails."""
    head = run(["git", "rev-parse", "HEAD"], repo).strip()
    clean = tmp_path / "clean"
    build(repo / "packages" / "scrimmage", clean / "dist")
    assert run_stamp_step(clean, monkeypatch, head) == ""
    assert "stamped" in run_stamp_step(clean, monkeypatch, "0" * 40)  # not the tagged commit

    copy = tmp_path / "copy"
    shutil.copytree(repo, copy)
    source = copy / "packages" / "scrimmage" / "src" / "scrimmage" / "versions.py"
    source.write_text(source.read_text() + "\n# x\n")
    dirty = tmp_path / "dirty"
    build(copy / "packages" / "scrimmage", dirty / "dist")
    assert "stamped" in run_stamp_step(dirty, monkeypatch, head)


def test_a_stamp_file_someone_left_in_a_checkout_is_not_believed(
    repo: Path, tmp_path: Path
) -> None:
    """Only an unpacked sdist has its stamp already: in a checkout the build asks git, says the
    stray file is dirt, and ships one stamp, its own."""
    copy = tmp_path / "copy"
    shutil.copytree(repo, copy)
    head = run(["git", "rev-parse", "HEAD"], copy).strip()
    package = copy / "packages" / "scrimmage"
    fake = {"commit": "f" * 40, "dirty": False}
    (package / "src" / "scrimmage" / "_build.json").write_text(json.dumps(fake) + "\n")
    sdist, wheel = build(package, tmp_path / "dist")
    assert stamps(sdist, wheel) == ({"commit": head, "dirty": True},) * 2
    with tarfile.open(sdist) as tar:
        assert [n for n in tar.getnames() if n.endswith("_build.json")] == [
            "scrimmage-0.1.0/src/scrimmage/_build.json"
        ]
