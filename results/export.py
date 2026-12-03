"""Copy a private records folder to its published place, changing two kinds of text.

Usage: python3 -I results/export.py SOURCE DEST --path OLD=NEW [--path OLD=NEW ...]

SOURCE is a records folder as `scrimmage test --records` wrote it (result.json, one
run-*.jsonl and run-*.log per run, and blobs/). DEST is made if it is missing.

What changes, and only this:

1. Paths on the machine that ran the test. Each `--path OLD=NEW` changes the text OLD to NEW
   wherever it appears. Give the longest paths first, such as the agent's virtual
   environment, then the folder that holds the lab. The pages use `<venv>`, `<python>` and `<lab>`.
   The same option changes the name of the config file that `result.json` records, to the name
   the file has here.
2. The machine's host name in every `proc.host` field, changed to `host`.
3. A provider's request id (`req_` and letters and digits), as it stands in an error text,
   changed to `req_redacted`. A request id names one call at the provider and means nothing
   to a reader. A provider's response and call ids (chatcmpl-, msg_, resp_, toolu_, call_) are
   kept, because they sit inside hashed bodies and grant no access.

Blobs are never changed. Only the blobs a cited run names are copied, because a blob is
named by the sha256 of its bytes, so a reader can check each one.
The export stops with an error if an OLD text or a host name is still in a text file.
It prints how many files it copied, how many it changed and how many pieces of text it changed.
"""

import json
import re
import shutil
import sys
from pathlib import Path

HOST = re.compile(r'("proc":\s*\{\s*"host":\s*")([^"]*)(")')
REQUEST_ID = re.compile(r"\breq_(?!redacted\b)[A-Za-z0-9]{10,}")
# A path no --path mapping covered. A model's own "/home/user/..." example is allowed.
LEFT_OVER = (
    re.compile(r"/home/(?!user/)[A-Za-z][\w.-]*/"),
    re.compile(r"/Users/\w+"),
    re.compile(r"/tmp/[A-Za-z]+-\d+/"),
)
HASH = re.compile(r"\b[0-9a-f]{64}\b")

# The runs a results page cites. A cited run is copied with the blobs its lines name.
CITED = {
    "20261201T080640Z-911b8f": [
        "run-123530cf3b09",
        "run-1e604235a9cc",
        "run-a302f4eaffd5",
        "run-a9434991b545",
        "run-5b41135b7b00",
        "run-21cc9e65e295",
        "run-55aa1dd8dfa0",
        "run-e60d44d893c6",
        "run-3ae7d3139105",
    ],
    "20261201T081036Z-d2a10d": [
        "run-1fecaa3937ff",
        "run-11d6a253ca50",
    ],
    "20261201T213411Z-4d7e38": [
        "run-55e5b47f4ed7",
        "run-1563ba5156c3",
    ],
    "20261201T080641Z-5e5777": ["run-fdb2ed7c6d62"],
    "20261201T083027Z-30b84c": ["run-39f8e65c8c36"],
    "20261201T091207Z-b28d7f": ["run-82edc4c35b11"],
    "20261201T213411Z-a5a7b5": ["run-de0eb4f03085"],
    "20261201T135300Z-21bcc1": ["run-8d636793269b"],
    "20261201T233748Z-7a2ba6": ["run-519f03f99ad7", "run-924a75d02be1"],
    "20261201T235124Z-b1c85a": ["run-69f8bca7e1c9"],
    "20261201T235437Z-48d329": ["run-7d8fba4ad4fc"],
    "20261129T114116Z-b1d641": ["run-95a56b4c9323", "run-ffb10dd866fb"],
}


def rewrite(text: str, paths_to_change: list[tuple[str, str]]) -> tuple[str, int, int, int]:
    """The text with its paths, host names and request ids changed, and how many of each."""
    paths = 0
    for old, new in paths_to_change:
        paths += text.count(old)
        text = text.replace(old, new)

    def host(match: re.Match[str]) -> str:
        return (
            match.group(0) if match.group(2) == "host" else f"{match.group(1)}host{match.group(3)}"
        )

    hosts = sum(1 for m in HOST.finditer(text) if m.group(2) != "host")
    text = HOST.sub(host, text)
    ids = len(REQUEST_ID.findall(text))
    return REQUEST_ID.sub("req_redacted", text), paths, hosts, ids


def host_names(text: str) -> set[str]:
    return {m.group(2) for m in HOST.finditer(text)} - {"host"}


def export(source: Path, dest: Path, paths: list[tuple[str, str]]) -> dict[str, int]:
    cited = CITED.get(source.name)
    if cited is None:
        raise SystemExit(f"export: {source.name} is not a folder a page cites; see CITED")
    dest.mkdir(parents=True, exist_ok=True)
    hosts: set[str] = set()
    for path in sorted(source.iterdir()):
        if path.is_file():
            hosts |= host_names(path.read_text(encoding="utf-8"))
    totals = {"files": 0, "files_changed": 0, "paths": 0, "hosts": 0, "ids": 0, "blobs": 0}
    needed: set[str] = set()
    for path in sorted(source.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue
        text = path.read_text(encoding="utf-8")
        changed, path_count, host_count, id_count = rewrite(text, paths)
        for name in hosts:
            if name in changed:
                raise SystemExit(f"export: the host name is still in {path.name}")
        for old, _ in paths:
            if old in changed:
                raise SystemExit(f"export: {old} is still in {path.name}")
        for shape in LEFT_OVER:
            found = shape.search(changed)
            if found:
                raise SystemExit(
                    f"export: {found.group(0)} is left in {path.name}; map it with --path"
                )
        (dest / path.name).write_text(changed, encoding="utf-8", newline="")
        totals["files"] += 1
        totals["files_changed"] += changed != text
        totals["paths"] += path_count
        totals["hosts"] += host_count
        totals["ids"] += id_count
        run = path.name.removesuffix(".jsonl")
        if path.suffix == ".jsonl" and run in cited:
            needed |= set(HASH.findall(text))
    blobs = dest / "blobs"
    for name in sorted(needed):
        blob = source / "blobs" / name
        if blob.is_file():
            blobs.mkdir(exist_ok=True)
            shutil.copyfile(blob, blobs / name)
            totals["blobs"] += 1
    return totals


def main(argv: list[str]) -> int:
    args = argv[1:]
    paths: list[tuple[str, str]] = []
    while "--path" in args:
        at = args.index("--path")
        old, _, new = args[at + 1].partition("=") if at + 1 < len(args) else ("", "", "")
        if not old or not new:
            print(__doc__)
            return 2
        paths.append((old, new))
        del args[at : at + 2]
    if len(args) != 2 or not paths:
        print(__doc__)
        return 2
    totals = export(Path(args[0]), Path(args[1]), paths)
    print(json.dumps(totals, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
