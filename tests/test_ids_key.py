"""The run's own key for the hashes of record values lives in memory and in the plan sent to the
SDK. It is never written to a record, a result file, a side folder, a log or the terminal."""

import gzip
import json
import secrets
import tempfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import test_write_after_failed_read as writes
from conftest import Project, main
from scrimmage import config
from scrimmage import plan as planner


def decoded(data: bytes) -> Iterator[bytes]:
    """The bytes of a file, and what they hold when gzip or zlib makes them."""
    yield data
    for decode in (gzip.decompress, zlib.decompress):
        try:
            yield decode(data)
        except (OSError, zlib.error, EOFError):
            continue


def scan(root: Path, needles: list[str]) -> tuple[list[str], int]:
    """The files under root that hold a needle, in either case, as is or decoded, and how many
    files were read."""
    hits: list[str] = []
    files = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        files += 1
        for blob in decoded(path.read_bytes()):
            low = blob.lower()
            hits += [str(path) for n in needles if n.lower().encode() in low]
    return hits, files


@pytest.mark.design("write_ids.key_never_written")
def test_each_plan_gets_its_own_random_key(tmp_path: Path) -> None:
    (tmp_path / "scrimmage.toml").write_text(writes.toml())
    cfg = config.load(tmp_path / "scrimmage.toml")
    row = planner.rows(cfg)[0]
    keys = [planner.plan_for(cfg, row, "run-1").ids_key for _ in range(3)]
    assert len(set(keys)) == 3 and all(len(k) == 32 for k in keys)


@pytest.mark.design("write_ids.key_never_written")
@pytest.mark.slow
@pytest.mark.parametrize("as_json", [False, True])
def test_the_run_key_is_in_no_file_and_not_on_the_terminal(
    project: Project,
    fake_openai: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    as_json: bool,
) -> None:
    keys: list[str] = []
    real = secrets.token_hex

    def recording(nbytes: int) -> str:
        key = real(nbytes)
        if nbytes == 16:  # the size of a run key; run names and tokens are other sizes
            keys.append(key)
        return key

    monkeypatch.setattr(secrets, "token_hex", recording)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    fake = fake_openai(writes.WROTE_AFTER)
    project.toml.write_text(writes.toml())
    monkeypatch.setenv("OPENAI_BASE_URL", fake.base_url)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    project.capsys.readouterr()
    code = main(["test", str(project.toml), *(["--json"] if as_json else [])])
    captured = project.capsys.readouterr()
    assert code == 0, captured.out + captured.err
    assert len(keys) >= 2 and len(set(keys)) == len(keys)  # a key for each run, none repeated
    # The scan is not vacuous: the run kept hashed ids, and the check used them.
    lines = [
        json.loads(text)
        for f in (project.root / "scrimmage-runs").glob("*/*.jsonl")
        for text in f.read_text().splitlines()
    ]
    assert any(x.get("ids") for x in lines)
    hits, files = scan(tmp_path, keys)
    assert files > 5 and not hits, hits
    for key in keys:
        assert key.lower() not in (captured.out + captured.err).lower()
