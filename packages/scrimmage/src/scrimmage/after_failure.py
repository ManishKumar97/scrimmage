"""A write after a failed read, found in a run's record.

The failed read is a call the test's fault made fail. A write is a call the team listed as one.
The two are linked by time and by process, not by what they touched: a write that starts after the
failed read ended, with no later successful call of the same label between, is found. Any
arguments count: a retry spelled another way is still a retry. But the agent must have been able
to see the failure when it issued the retry: a model call started after the failed call ended
and before the retry. The rest of a parallel batch, issued in the same model reply, is not one.

Standard library only, so that `show` can read it without the runner. It never raises on a line it
cannot read; it skips it. It skips a line marked "evaluator" too: a scorer that replays the
agent's reads and writes is not the agent.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Found:
    read: Doc  # the failed read's line
    writes: list[Doc]  # every write line it covers, in start order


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


def find(lines: Sequence[object], is_write: Callable[[Doc], bool]) -> Found | None:
    """The first failed read that covers a write, with every write it covers; None when none.

    Lines are read by their start and duration, never by seq, which is the order calls ended.
    """
    by_process: dict[str, list[Timed]] = {}
    for raw in lines:
        entry = timed(raw)
        if entry is None:
            continue
        by_process.setdefault(process_of(entry.line), []).append(entry)
    best: tuple[datetime, Found] | None = None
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
            if covered and (best is None or read.start < best[0]):
                best = (read.start, Found(read.line, covered))
    return None if best is None else best[1]
