"""The values of a call's arguments that can tie one call to another: ids, numbers and paths.

The gate reads them from the whole arguments, after secrets are removed, and the line keeps
only a short hash of each, so a value never goes past the preview and two calls still match
exactly. `after_failure` compares the hashes of a failed read with those of a later write.

A value is comparable when it looks like a name for one thing: a reference number, an id, a
path. Free text is never split into words, as a word the user typed is not data from the
read. Standard library only, so that `show` can read a record without the runner.
"""

import hashlib
import json
import posixpath
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import cast

from scrimmage.redact import REMOVED, URL_PART_REMOVED

MIN_LENGTH, MAX_LENGTH = 4, 200
MAX_IDS = 32  # entries a line keeps, so a large argument object cannot grow a line
MAX_UP = 8  # folders above a path that a line keeps
MAX_DEPTH = 24
HASH_CHARS = 16

DATE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[t ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:z|[+-]\d{2}:?\d{2})?)?"
)
CLOCK = re.compile(r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:z|[+-]\d{2}:?\d{2})?")
VERSION = re.compile(r"v\d+")
ID_ENDS = ("_id", "_number", "_path", "path", "_key", "uuid", "_ref", "code", "locator")

Entry = dict[str, object]


def id_like(key: str) -> bool:
    """Whether a key name says its value names one thing."""
    low = key.lower()
    return (
        key in ("id", "ID")
        or key.endswith("Id")
        or low.endswith(ID_ENDS)
        or low.startswith("confirmation")
    )


def normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip().casefold()


def comparable_text(text: str, key: str) -> str | None:
    """The normal form of a string value when it is comparable, else None."""
    if REMOVED in text or URL_PART_REMOVED in text:
        return None  # a removed secret is never a value to compare
    value = normal(text)
    if not MIN_LENGTH <= len(value) <= MAX_LENGTH or any(c.isspace() for c in value):
        return None
    if DATE.fullmatch(value) or CLOCK.fullmatch(value):
        return None
    if any(c.isdigit() for c in value) or "/" in value or id_like(key):
        return value
    return None


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "backslashreplace")).hexdigest()[:HASH_CHARS]


def folders(path: str) -> list[str]:
    """The folders above a normalized path, nearest first, never the root."""
    out: list[str] = []
    parent = posixpath.dirname(path)
    while parent not in ("", "/", path) and len(out) < MAX_UP:
        out.append(parent)
        path, parent = parent, posixpath.dirname(parent)
    return out


def entry(key: str, value: str) -> Entry:
    """The line's entry for a comparable value; a path also names the folders above it, so a
    failed read of a folder links a write to a file in it."""
    if value[:1] == "/":  # a path
        value = posixpath.normpath(value)
        found: Entry = {"key": key, "h": digest(value)}
        up = [digest(f) for f in folders(value)]
        if up:
            found["up"] = up
        return found
    return {"key": key, "h": digest(value)}


def leaves(node: object, key: str, depth: int, out: list[Entry]) -> None:
    if len(out) >= MAX_IDS or depth > MAX_DEPTH:
        return
    if isinstance(node, Mapping):
        for name, child in cast("Mapping[object, object]", node).items():
            leaves(child, str(name), depth + 1, out)
    elif isinstance(node, list):  # an index is skipped: the key stays the one above it
        for child in cast("list[object]", node):
            leaves(child, key, depth + 1, out)
    elif isinstance(node, str):
        value = comparable_text(node, key)
        if value is not None:
            out.append(entry(key, value))
    elif isinstance(node, int) and not isinstance(node, bool) and id_like(key):
        out.append(entry(key, str(node)))


def unique(items: Sequence[Entry]) -> list[Entry]:
    seen: set[tuple[object, object]] = set()
    kept: list[Entry] = []
    for item in items:
        mark = (item["key"], item["h"])
        if mark not in seen and len(kept) < MAX_IDS:
            seen.add(mark)
            kept.append(item)
    return kept


def of_document(doc: object) -> list[Entry]:
    """The entries of arguments already read from JSON, without a repeat."""
    out: list[Entry] = []
    leaves(doc, "", 0, out)
    return unique(out)


def of_text(text: str) -> list[Entry]:
    """The entries of arguments as JSON text with secrets already removed; none when the text
    is not JSON. Never raises: the call is only observed."""
    try:
        return of_document(json.loads(text))
    except Exception:
        return []


def of_path(path: str) -> list[Entry]:
    """For a web request: the path segments that hold a digit, under the key `path`. A version
    segment such as v2 names the API, not a thing. The body is not read, as it is not kept whole."""
    out: list[Entry] = []
    for segment in path.split("?")[0].split("/"):
        value = comparable_text(segment, "path")
        if value is not None and not VERSION.fullmatch(value) and any(c.isdigit() for c in value):
            out.append(entry("path", value))
    return unique(out)
