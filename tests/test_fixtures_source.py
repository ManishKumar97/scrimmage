"""SOURCE.md says where each saved Anthropic reply came from, and holds its sha256."""

import hashlib
import re
from pathlib import Path

FOLDER = Path(__file__).parent / "fixtures" / "anthropic"
SOURCE = (FOLDER / "SOURCE.md").read_text()
# A table row that starts with a file name and ends with its sha256.
ROW = re.compile(r"^\| `([^`]+)` \|.*\| `([0-9a-f]{64})` \|$", re.MULTILINE)


def test_every_file_is_listed_and_was_not_edited() -> None:
    files = [file for file in FOLDER.iterdir() if file.name != "SOURCE.md"]
    hashes = [(file.name, hashlib.sha256(file.read_bytes()).hexdigest()) for file in files]
    assert sorted(ROW.findall(SOURCE)) == sorted(hashes)


def test_only_a_real_capture_is_named_real() -> None:
    captures, others = SOURCE.split("## Not obtained")
    assert all(name.startswith("real_") for name, _ in ROW.findall(captures))
    assert all(name.startswith(("doc_", "made_")) for name, _ in ROW.findall(others))
