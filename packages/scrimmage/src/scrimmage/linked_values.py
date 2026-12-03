"""The values of a call's arguments that can tie one call to another: ids, numbers and paths.

The gate reads them from the whole arguments, after secrets are removed, and the line keeps
only a short keyed hash of each (HMAC-SHA256 under a random key of the run, held by the runner
and the SDK only), so a value never goes past the preview, two calls of one run still match
exactly, and no one holding the record alone can reverse or compare them. `after_failure`
compares the hashes of a failed read with those of a later write.

One invariant keeps the check honest: a line is complete only if every leaf under an id-like
or path-like key gave a usable value. A leaf there that was rejected (a float, a short integer,
a date, a value with a space, one over the length limit, a removed secret, a web address with
nothing to compare) marks the line `ids_cut`, and a pair with a cut line that shares no value
is read as time. The same holds for an entry the rule cannot place (`open`) and for values
left out by a limit. A pair is called unlinked only when every value was seen.

A value is comparable when it looks like a name for one thing: a reference number, an id, a
path. Free text is never split into words, as a word the user typed is not data from the
read. Standard library only, so that `show` can read a record without the runner.
"""

import hashlib
import hmac
import json
import posixpath
import re
import unicodedata
from collections.abc import Mapping
from typing import NamedTuple, cast
from urllib.parse import unquote

from scrimmage.redact import REMOVED, URL_PART_REMOVED

MIN_LENGTH, MAX_LENGTH = 4, 200
MAX_IDS = 32  # entries a line keeps, so a large argument object cannot grow a line
MAX_LEAVES = 2000  # leaves read before the walk stops and the line says it was cut
MAX_UP = 8  # folders above a path that an entry keeps
MAX_TAILS = 64  # suffix hashes an absolute path keeps, to match it with a relative path
MAX_DEPTH = 24
HASH_CHARS = 16

DATE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[t ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:z|[+-]\d{2}:?\d{2})?)?"
)
CLOCK = re.compile(r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:z|[+-]\d{2}:?\d{2})?")
VERSION = re.compile(r"v\d+")
ID_ENDS = (
    "_id",
    "_ids",
    "-id",
    "-ids",
    "_number",
    "_path",
    "path",
    "_key",
    "uuid",
    "_ref",
    "locator",
)
MIME = re.compile(
    r"(?:application|text|image|audio|video|font|multipart|message|model|example)/[a-z0-9][a-z0-9.+_-]*"
)
PATH_ENDS = ("path", "dir", "directory", "file", "filename", "folder", "uri")
SKIPPED_KEYS = ("self",)  # a bound method's own object, never an argument of the call

Entry = dict[str, object]


class Values(NamedTuple):
    """What a call's arguments hold that can tie it to another call, and whether the list is
    whole: cut, the walk stopped or entries were left out, so another value may be hidden."""

    entries: list[Entry]
    cut: bool = False


def id_like(key: str, value: str | None = None) -> bool:
    """Whether a key name says its value names one thing. A key that says so only by ending in
    `code` (lang_code, status_code) needs a digit in the value, when the value is given."""
    low = key.lower()
    if (
        key in ("id", "ID", "ids")
        or key.endswith(("Id", "ID", "Ids", "IDs"))
        or low.endswith(ID_ENDS)
        or low.startswith("confirmation")
    ):
        return True
    return low.endswith("code") and (value is None or any(c.isdigit() for c in value))


def relevant(key: str) -> bool:
    """Whether a leaf under this key must give a value, or else the line is cut. A key ending in
    `code` counts here with no digit needed: a value there that is dropped may be the shared one."""
    return path_like(key) or id_like(key)


def path_like(key: str) -> bool:
    """Whether a key name says its value is a place on a disk."""
    return key.lower().endswith(PATH_ENDS)


def normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip().casefold()


def cleaned(text: str) -> str | None:
    """The value as it is compared: a leading #, file:// and ./ taken off, leading zeros of a
    number dropped. None for a web address, which names a service and not a thing."""
    value = normal(text).lstrip("#").replace("\\", "/")
    if value.startswith("file://"):
        value = value[len("file://") :]
        value = value[value.find("/") :] if "/" in value else ""
    if "://" in value:
        return None
    while value.startswith("./"):
        value = value[2:]
    if value.isdigit():
        value = value.lstrip("0")
    return value


def comparable_text(text: str, key: str) -> tuple[str, bool] | None:
    """The normal form of a string value and whether it is a path, when it is comparable."""
    if REMOVED in text or URL_PART_REMOVED in text:
        return None  # a removed secret is never a value to compare
    value = cleaned(text)
    if value is None or not MIN_LENGTH <= len(value) <= MAX_LENGTH:
        return None
    if any(c.isspace() for c in value) or DATE.fullmatch(value) or CLOCK.fullmatch(value):
        return None
    on_disk = (
        value[:1] in ("/", "~")
        or ("/" in value and not MIME.fullmatch(value))
        or (path_like(key) and not VERSION.fullmatch(value))
    )
    if on_disk or any(c.isdigit() for c in value) or id_like(key, value):
        return value, on_disk
    return None


def segment_values(path: str, decoded: bool = False) -> tuple[list[str], bool]:
    """The path segments of a web address that hold a digit, percent-decoded first, and whether
    a segment held a removed secret. A version segment such as v2 names the API, not a thing."""
    out: list[str] = []
    removed = False
    for segment in path.split("?")[0].split("#")[0].split("/"):
        text = segment if decoded else unquote(segment)
        if REMOVED in text or URL_PART_REMOVED in text:
            removed = True
            continue
        found = comparable_text(text, "")
        if found is None or found[1] or VERSION.fullmatch(found[0]):
            continue
        if any(c.isdigit() for c in found[0]) and found[0] not in out:
            out.append(found[0])
    return out, removed


def read_leaf(text: str, key: str) -> tuple[list[tuple[str, str, bool]], bool]:
    """What a string leaf gives, as (key, value, is a path), and whether it was rejected. A web
    address is read by its path segments that hold a digit, under the key `path`."""
    if not text.strip():
        return [], False
    if REMOVED in text or URL_PART_REMOVED in text:
        return [], True
    norm = normal(text).lstrip("#")
    if "://" in norm and not norm.startswith("file://"):
        rest = norm.split("://", 1)[1].split("?")[0].split("#")[0]
        values, removed = segment_values(rest[rest.find("/") :] if "/" in rest else "")
        return [("path", v, False) for v in values], removed or not values
    found = comparable_text(text, key)
    if found is None:
        return [], True
    return [(key, found[0], found[1])], False


def digest(value: str, secret: str = "") -> str:
    """The keyed hash a line keeps in place of a value. The key is the run's own."""
    raw = value.encode("utf-8", "backslashreplace")
    return hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()[:HASH_CHARS]


def parents(path: str) -> list[str]:
    """The folders above a normalized path, nearest first, never the root."""
    out: list[str] = []
    parent = posixpath.dirname(path)
    while parent not in ("", "/", path):
        out.append(parent)
        path, parent = parent, posixpath.dirname(parent)
    return out


def suffixes(path: str) -> list[str]:
    """Every run of segments that ends a path: notes/todo.md and todo.md for /notes/todo.md."""
    parts = [p for p in path.split("/") if p]
    return ["/".join(parts[i:]) for i in range(len(parts))]


def entry(key: str, value: str, secret: str = "", on_disk: bool = False) -> Entry:
    """The line's entry for a comparable value. A path also names the folders above it, so a
    failed read of a folder links a write to a file in it, and an absolute path names its
    suffixes, so a relative path can be matched with it. A path the rule cannot place, a relative
    one, one at a home folder, or one deeper than the entry keeps, is `open`: it may be the same
    place as a value it does not show."""
    if not on_disk:
        return {"key": key, "h": digest(value, secret)}
    home = value.startswith("~")
    value = posixpath.normpath(value)
    relative = value[:1] != "/"
    found: Entry = {"key": key, "h": digest(value, secret)}
    above = parents(value)
    if above:
        found["up"] = [digest(f, secret) for f in above[:MAX_UP]]
    tails = [] if relative else list(dict.fromkeys(t for p in [value, *above] for t in suffixes(p)))
    if tails:
        found["tails"] = [digest(t, secret) for t in tails[:MAX_TAILS]]
    if relative:
        found["rel"] = True
    if relative or home or len(above) > MAX_UP or len(tails) > MAX_TAILS:
        found["open"] = True
    return found


class Walk:
    """One pass over arguments: the entries, and whether a limit stopped it."""

    def __init__(self, secret: str) -> None:
        self.secret = secret
        self.entries: list[Entry] = []
        self.leaves = 0
        self.cut = False

    def go(self, node: object, key: str, depth: int) -> None:
        if depth > MAX_DEPTH or self.leaves > MAX_LEAVES:
            self.cut = True
            return
        if isinstance(node, Mapping):
            for name, child in cast("Mapping[object, object]", node).items():
                if str(name) not in SKIPPED_KEYS:
                    self.go(child, str(name), depth + 1)
        elif isinstance(node, list):  # an index is skipped: the key stays the one above it
            for child in cast("list[object]", node):
                self.go(child, key, depth + 1)
        elif isinstance(node, str):
            self.leaves += 1
            items, rejected = read_leaf(node, key)
            for name, value, on_disk in items:
                self.entries.append(entry(name, value, self.secret, on_disk))
            if rejected and relevant(key):
                self.cut = True  # a value there that was not read: another may be hidden
        elif isinstance(node, (int, float)) and not isinstance(node, bool):
            self.leaves += 1
            text = str(node)
            if not relevant(key):
                return
            if isinstance(node, int) and len(text) >= MIN_LENGTH:
                self.entries.append(entry(key, text, self.secret))
            else:
                self.cut = True


def keep(items: list[Entry], cut: bool) -> Values:
    """The entries without a repeat, those under an id-like key or naming a path first, at most
    MAX_IDS. Any that are left out make the list cut."""
    seen: set[tuple[object, object]] = set()
    unique: list[Entry] = []
    for item in items:
        mark = (item["key"], item["h"])
        if mark not in seen:
            seen.add(mark)
            unique.append(item)
    unique.sort(key=lambda item: not (id_like(str(item["key"])) or "up" in item or "tails" in item))
    return Values(unique[:MAX_IDS], cut or len(unique) > MAX_IDS)


def read(doc: object, secret: str = "") -> Values:
    """The values of arguments already read from JSON."""
    walk = Walk(secret)
    walk.go(doc, "", 0)
    return keep(walk.entries, walk.cut)


def read_text(text: str, secret: str = "") -> Values:
    """The values of arguments as JSON text with secrets already removed. Text that is not
    JSON holds none. Never raises: the call is only observed."""
    try:
        return read(json.loads(text), secret)
    except RecursionError:
        return Values([], True)
    except ValueError:
        return Values([])


def read_path(path: str, secret: str = "", decoded: bool = False) -> Values:
    """For a web request: the path segments that hold a digit, under the key `path`, read after
    percent-decoding (unless `decoded`). A segment that held a removed secret cuts the line. The
    body is not read, as it is not kept whole."""
    values, removed = segment_values(path, decoded)
    return keep([entry("path", v, secret) for v in values], removed)


def of_document(doc: object, secret: str = "") -> list[Entry]:
    return read(doc, secret).entries


def of_text(text: str, secret: str = "") -> list[Entry]:
    return read_text(text, secret).entries


def of_path(path: str, secret: str = "") -> list[Entry]:
    return read_path(path, secret).entries
