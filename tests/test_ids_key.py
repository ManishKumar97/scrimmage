"""The key that hashes the ids in a record is made for one run and is never written anywhere.

With the key, a reader of the record could try guesses until one gives the same hash.
"""

import tempfile
import zlib
from pathlib import Path
from typing import Any

import pytest

from conftest import Project, main
from scrimmage import config
from scrimmage import plan as planner
from test_write_after_failed_read import WROTE_AFTER, toml


def unpacked(data: bytes) -> bytes:
    """The content of a gzip or zlib file, or nothing for any other file."""
    try:
        return zlib.decompress(data, wbits=zlib.MAX_WBITS | 32)  # 32 accepts both formats
    except zlib.error:
        return b""


def test_each_plan_gets_its_own_random_key(tmp_path: Path) -> None:
    settings = tmp_path / "scrimmage.toml"
    settings.write_text(toml())
    loaded = config.load(settings)
    row = planner.rows(loaded)[0]
    first, second = [planner.plan_for(loaded, row, "run-1").ids_key for _ in range(2)]
    assert first != second
    assert len(first) == len(second) == 32


@pytest.mark.slow
@pytest.mark.parametrize("options", [[], ["--json"]], ids=["text", "json"])
def test_the_run_key_is_in_no_file_and_not_on_the_terminal(
    options: list[str],
    project: Project,
    fake_openai: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    keys: list[str] = []
    real_plan_for = planner.plan_for

    def plan_for(*args: Any) -> planner.Plan:
        plan = real_plan_for(*args)
        keys.append(plan.ids_key)
        return plan

    monkeypatch.setattr(planner, "plan_for", plan_for)
    # Temporary files go under tmp_path too, so the search below reads them.
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("OPENAI_BASE_URL", fake_openai(WROTE_AFTER).base_url)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    project.toml.write_text(toml())

    code = main(["test", str(project.toml), *options])
    captured = project.capsys.readouterr()
    assert code == 0, captured.out + captured.err
    assert len(keys) == len(set(keys)) == 4  # two rows of two runs

    records = list(project.root.glob("scrimmage-runs/*/*.jsonl"))
    assert any('"ids":' in record.read_text() for record in records)
    outputs = {str(path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    outputs["terminal"] = (captured.out + captured.err).encode()
    for name, output in outputs.items():
        for key in keys:
            assert key.encode() not in output.lower(), name
            assert key.encode() not in unpacked(output).lower(), name
