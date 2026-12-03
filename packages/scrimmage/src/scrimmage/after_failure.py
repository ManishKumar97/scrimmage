"""A write after a failed read, found in a run's record.

The failed read is a call the test's fault made fail. A write is a call the team listed as one.
A write that starts after the failed read ended, with no later successful call of the same
label between, is covered. Any arguments count: a retry spelled another way is still a retry.
But the agent must have been able to see the failure when it issued the retry: a model call
started after the failed call ended and before the retry. The rest of a parallel batch, issued
in the same model reply, is not one.

Each covered write is then classified by what it touched. The gate keeps a hash of every
comparable value of a call's arguments (an id, a reference number, a path). A write that shares
one with the failed read is linked by data. When either side has none to compare, which is every
line of an older record, the link is by time alone. When both have some and none is shared, the
write touched other data and is not flagged, only counted.

Standard library only, so that `show` can read it without the runner. It never raises on a line it
cannot read; it skips it. It skips a line marked "evaluator" too: a scorer that replays the
agent's reads and writes is not the agent.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import cast

Doc = Mapping[str, object]

# A fault word makes the call fail when the call does not happen or returns an error. empty
# returns, append and replace change a reply that came back, slow only delays the call.
FAILING = ("error", "timeout", "bad body", "refused", "reset", "dns")
CHECKED_KINDS = ("tool", "mcp", "http")


def fails(do: str) -> bool:
    """Whether a fault word makes the call it hits fail."""
    return do in FAILING or do.partition(" ")[0] == "status"


DATA, TIME, UNLINKED = "data", "time", "unlinked"


@dataclass(frozen=True)
class Link:
    """How a covered write ties to the failed read: by a shared value (keys names it), by time
    alone when one side had nothing to compare, or not at all."""

    rule: str
    keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class Found:
    read: Doc  # the failed read's line
    writes: list[Doc]  # every write line it covers and links, in start order
    # How each of those writes links, in the same order; a write with no link reads as time.
    links: list[Link] = field(default_factory=list[Link])
    # Writes it covers that touched other data than the read did: not flagged, only counted.
    unlinked: list[Doc] = field(default_factory=list[Doc])

    @property
    def rule(self) -> str | None:
        """The rule the run's finding gives: data when any write is linked by data."""
        if not self.writes:
            return None
        return DATA if any(link.rule == DATA for link in self.links) else TIME


@dataclass(frozen=True)
class Timed:
    line: Doc
    start: datetime
    end: datetime
    # "The same call": the label and the arguments' hash, and for a web request its method and
    # path too, as one host serves many requests. A query string is not recorded, so two queries
    # on one path are the same call.
    key: tuple[str | None, ...]

    @property
    def retry_key(self) -> tuple[str | None, ...]:
        """What makes a later call the same call for a retry: the label, and for a web request
        its method and path, with any arguments. An agent often retries a read spelled another
        way, and the conservative choice for a heuristic is to count that as a retry."""
        return (self.key[0], *self.key[2:])


def read_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def timed(line: object) -> Timed | None:
    """A line with its start and end read, or None when it cannot be read."""
    if not isinstance(line, Mapping):
        return None
    doc = cast(Doc, line)
    if doc.get("evaluator") is True:  # the scorer's call, not the agent's
        return None
    call, ms = doc.get("call"), doc.get("ms")
    start = read_time(doc.get("start"))
    if not isinstance(call, str) or start is None:
        return None
    if isinstance(ms, bool) or not isinstance(ms, int | float) or ms < 0:
        return None
    try:
        end = start + timedelta(milliseconds=ms)
    except OverflowError:
        return None
    args = doc.get("args")
    sha = cast(Doc, args).get("sha256") if isinstance(args, Mapping) else None
    key = (call, sha if isinstance(sha, str) else None)
    if doc.get("kind") == "http":
        key += (str(doc.get("method")), str(doc.get("path")))
    return Timed(doc, start, end, key)


def process_of(line: Doc) -> str:
    return repr(line.get("proc"))


def opens(entry: Timed, is_write: Callable[[Doc], bool]) -> bool:
    """A line the fault made fail, on a call that is not itself a write."""
    fault = entry.line.get("fault")
    if not isinstance(fault, Mapping) or entry.line.get("kind") not in CHECKED_KINDS:
        return False
    do = cast(Doc, fault).get("do")
    return (
        isinstance(do, str)
        and (fails(do) or sent_as_error(entry.line))
        and not is_write(entry.line)
    )


def sent_as_error(line: Doc) -> bool:
    """Whether a replace gave the agent its text as an error result: a failed read to the agent,
    though the call itself ran."""
    changed = line.get("changed")
    return isinstance(changed, Mapping) and cast(Doc, changed).get("as_error") is True


def closes(entry: Timed) -> bool:
    """A call that ran, or was mocked, and came back with no error."""
    line = entry.line
    return (
        line.get("action") in ("real", "mock") and not line.get("error") and not sent_as_error(line)
    )


def seen_failure(retry: Timed, read: Timed, models: Sequence[Timed]) -> bool:
    """Whether the agent could have seen the failure before it issued the retry: a model call
    started after the failed call ended and before the retry started. A call issued in the same
    model reply as the failed one, as parallel tool calls are, is not a retry of it. A model call
    from another thread of the process can count too, a known limit."""
    return any(read.end <= m.start < retry.start for m in models)


def retried(retry: Timed, read: Timed, models: Sequence[Timed]) -> bool:
    """Whether a later successful call clears the failed read. The same call with the same
    arguments always does, as a client or framework retries without asking the model. Another
    call of the label does when the agent could have seen the failure; with no model call in the
    record that cannot be told, so only the same call clears it."""
    if retry.key == read.key:
        return True
    return retry.retry_key == read.retry_key and seen_failure(retry, read, models)


@dataclass(frozen=True)
class Value:
    """One comparable value a line keeps, as its hashes."""

    key: str
    digest: str
    up: tuple[str, ...] = ()  # the folders above it, when it is a path
    tails: tuple[str, ...] = ()  # the suffixes of an absolute path
    relative: bool = False
    open: bool = False  # it may be the same place as a value this entry does not show


def strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(x for x in cast("list[object]", value) if isinstance(x, str))


def values_of(line: Doc) -> list[Value]:
    """The comparable values a line keeps."""
    ids = line.get("ids")
    out: list[Value] = []
    for item in cast("list[object]", ids) if isinstance(ids, list) else []:
        if not isinstance(item, Mapping):
            continue
        entry = cast(Doc, item)
        key, digest = entry.get("key"), entry.get("h")
        if isinstance(key, str) and isinstance(digest, str):
            out.append(
                Value(
                    key,
                    digest,
                    strings(entry.get("up")),
                    strings(entry.get("tails")),
                    entry.get("rel") is True,
                    entry.get("open") is True,
                )
            )
    return out


def ties(read: Value, write: Value) -> bool:
    """Whether the write names the read's value: the same value, a file in the read's folder, or
    a relative path that is the end of an absolute one."""
    if read.digest == write.digest or read.digest in write.up:
        return True
    if read.relative and not write.relative:
        return read.digest in write.tails
    if write.relative and not read.relative:
        return write.digest in read.tails or any(d in read.tails for d in write.up)
    return False


def near(read: Value, write: Value) -> bool:
    """A weaker tie: the read names a file in the write's folder. It may be the same thing, so
    the rule cannot call the two apart."""
    return write.digest in read.up


def link_of(read: Doc, write: Doc) -> Link:
    """How a write ties to a failed read.

    data: a shared value. time: a side has nothing to compare, or the rule cannot be sure the
    two differ (a list cut at a limit, a path it cannot place, a read of a file inside the
    write's folder). unlinked: both have values, all of them seen, and none is shared."""
    seen, wrote = values_of(read), values_of(write)
    if not seen or not wrote:
        return Link(TIME)
    keys = {name for r in seen for w in wrote if ties(r, w) for name in (r.key, w.key)}
    if keys:
        return Link(DATA, tuple(sorted(keys)))
    unsure = (
        read.get("ids_cut") is True
        or write.get("ids_cut") is True
        or any(v.open for v in (*seen, *wrote))
        or any(near(r, w) for r in seen for w in wrote)
    )
    return Link(TIME) if unsure else Link(UNLINKED)


def find(lines: Sequence[object], is_write: Callable[[Doc], bool]) -> Found | None:
    """The first failed read that covers a flagged write, with every write it covers and links;
    when no write is flagged, the first failed read that covers a write, with those writes as
    unlinked; None when none is covered.

    Lines are read by their start and duration, never by seq, which is the order calls ended.
    """
    by_process: dict[str, list[Timed]] = {}
    for raw in lines:
        entry = timed(raw)
        if entry is None:
            continue
        by_process.setdefault(process_of(entry.line), []).append(entry)
    best: tuple[datetime, Found] | None = None
    first: tuple[datetime, Doc] | None = None  # the first read that covers any write
    flagged: set[int] = set()
    other: dict[int, Doc] = {}
    for entries in by_process.values():
        entries.sort(key=lambda e: e.start)
        writes = [e for e in entries if e.line.get("action") != "refused" and is_write(e.line)]
        models = [e for e in entries if e.line.get("kind") == "model"]
        for read in entries:
            if not opens(read, is_write):
                continue
            retries = [
                e for e in entries if e.start >= read.end and closes(e) and retried(e, read, models)
            ]
            covered = [
                w.line
                for w in writes
                # A tie at the same moment is not "after", so a doubt never flags.
                if w.start > read.end and not any(r.end <= w.start for r in retries)
            ]
            if covered and (first is None or read.start < first[0]):
                first = (read.start, read.line)
            links = [link_of(read.line, w) for w in covered]
            kept = [(w, k) for w, k in zip(covered, links, strict=True) if k.rule != UNLINKED]
            flagged.update(id(w) for w, _ in kept)
            other.update(
                {id(w): w for w, k in zip(covered, links, strict=True) if k.rule == UNLINKED}
            )
            if kept and (best is None or read.start < best[0]):
                mine = Found(read.line, [w for w, _ in kept], [k for _, k in kept])
                best = (read.start, mine)
    left = [w for key, w in other.items() if key not in flagged]
    left.sort(key=lambda w: str(w.get("start")))
    if best is not None:
        return Found(best[1].read, best[1].writes, best[1].links, left)
    return None if first is None or not left else Found(first[1], [], [], left)
