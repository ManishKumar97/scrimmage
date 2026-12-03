"""Findings: heuristic checks over a run's record. A finding never fails a row.

Each check reads the calls a run made and says what it saw, never that the agent was wrong.
It cannot know what a call was for, so every finding is a heuristic and is labelled so wherever
it is shown. Its text holds call labels and counts, never an argument or a result.

Five checks:
- a listed write with no successful listed read before it, in the same process;
- the same call, with the same arguments, made REPEATS or more times;
- a call retried after the fault stopped failing it, or RETRIES or more retries under a fault that
  always fires;
- a call a fault row made that no baseline run of the test made;
- a listed write that started after the fault failed a call, with no later successful call of
  the same label (any arguments), issued after a model call that saw the failure, between.
  The finding says which rule linked the two: data, when they share a value such as an id or
  a path (the text names the key, never the value), or time, when one side had nothing to
  compare. A write that touched other data than the failed read did is not a finding.

Standard library only, so that `show` can read it without the runner. It never raises on a line
it cannot read; it skips it. It skips a line marked "evaluator": a scorer that replays the
agent's calls is not the agent.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TypeVar, cast

from scrimmage import after_failure

Doc = Mapping[str, object]
L = TypeVar("L", bound=Mapping[str, object])  # a line, in whichever mapping type a caller holds

LABEL = "finding (a heuristic):"
WRITE_WITHOUT_READ = "write_without_read"
REPEATED_CALL = "repeated_call"
RETRY_PAST_SCHEDULE = "retry_past_schedule"
NEW_CALL = "new_call"
WRITE_AFTER_FAILED_READ = "write_after_failed_read"
KINDS = (WRITE_WITHOUT_READ, REPEATED_CALL, RETRY_PAST_SCHEDULE, NEW_CALL, WRITE_AFTER_FAILED_READ)

REPEATS = 3  # identical calls in one run that make a finding
RETRIES = 3  # calls to the faulted call after its fault line that make a retry loop
AGAIN = 2  # identical calls after a call that recovered that make a finding
SHOWN_EVIDENCE = 10  # lines a finding cites
SHOWN_CALLS = 3  # labels a finding's text names
CUT = 80  # characters of a call label kept in a text

# What a team reads, per kind: the sentence of a row's line, which then names the calls.
HEADS = {
    WRITE_WITHOUT_READ: "a listed write ran with no successful listed read before it, in the "
    "same process; arguments are not compared",
    REPEATED_CALL: f"the same call was made {REPEATS} or more times with the same arguments",
    RETRY_PAST_SCHEDULE: "a call was retried after it had recovered, or "
    f"{RETRIES} or more retries under a fault that always fires",
    NEW_CALL: "a call the baseline runs never made",
    WRITE_AFTER_FAILED_READ: "a listed write started after the fault failed a call, with no "
    "later successful call of the same label, issued after a model call that saw the failure, "
    "between; the finding says which rule linked the two: data, a value both calls hold, named "
    "by its key, or time, when one side had nothing to compare",
}
CALLS_KINDS = ("tool", "mcp", "http", "process")  # what the baseline comparison reads


@dataclass(frozen=True)
class Finding:
    """What one check saw in one run."""

    kind: str
    text: str
    calls: tuple[str, ...]  # the labels it names, each once
    evidence: tuple[tuple[int, object], ...]  # (seq, proc) of the lines it read
    # The same-call groups it covers, as repeat_key gives them, so another finding can leave
    # exactly those lines out. Not in the record.
    keys: tuple[tuple[str | None, ...], ...] = ()
    # For a write after a failed read: the rule that linked it, "data" or "time", and for data
    # the key names that matched. Never a value.
    rule: str | None = None
    matched: tuple[str, ...] = ()

    @property
    def doc(self) -> dict[str, object]:
        """As the run's summary line holds it."""
        doc: dict[str, object] = {
            "kind": self.kind,
            "text": self.text,
            "heuristic": True,
            "calls": list(self.calls),
            "evidence": [{"seq": seq, "proc": proc} for seq, proc in self.evidence],
        }
        if self.rule is not None:
            doc["rule"] = self.rule
            doc["matched_keys"] = list(self.matched)
        return doc


def from_doc(doc: object) -> Finding | None:
    """A finding read back from a summary line, or None when it is not one. Never raises."""
    if not isinstance(doc, Mapping):
        return None
    item = cast(Doc, doc)
    kind, text, calls, evidence = (item.get(k) for k in ("kind", "text", "calls", "evidence"))
    if kind not in KINDS or not isinstance(text, str):
        return None
    if not isinstance(calls, list) or not isinstance(evidence, list):
        return None
    cited: list[tuple[int, object]] = []
    for entry in cast("list[object]", evidence):
        if isinstance(entry, Mapping):
            seq = cast(Doc, entry).get("seq")
            if isinstance(seq, int) and not isinstance(seq, bool):
                cited.append((seq, cast(Doc, entry).get("proc")))
    names = tuple(str(c) for c in cast("list[object]", calls))
    rule, matched = item.get("rule"), item.get("matched_keys")
    keys = tuple(str(k) for k in cast("list[object]", matched)) if isinstance(matched, list) else ()
    return Finding(
        str(kind),
        text,
        names,
        tuple(cited),
        rule=rule if isinstance(rule, str) else None,
        matched=keys,
    )


def cut(label: str) -> str:
    return label if len(label) <= CUT else label[: CUT - 3] + "..."


def named(calls: Sequence[str]) -> str:
    """Up to SHOWN_CALLS labels, and a count of the rest."""
    shown = ", ".join(cut(c) for c in calls[:SHOWN_CALLS])
    more = len(calls) - SHOWN_CALLS
    return shown if more <= 0 else f"{shown} and {more} more"


def evidence_of(lines: Sequence[Doc]) -> tuple[tuple[int, object], ...]:
    out: list[tuple[int, object]] = []
    for line in lines[:SHOWN_EVIDENCE]:
        seq = line.get("seq")
        out.append(
            (seq if isinstance(seq, int) and not isinstance(seq, bool) else 0, line.get("proc"))
        )
    return tuple(out)


def agents_lines(lines: Sequence[object]) -> list[Doc]:
    """The lines the agent made: not a scorer's, and only those that can be read."""
    return [
        cast(Doc, x)
        for x in lines
        if isinstance(x, Mapping)
        and cast(Doc, x).get("evaluator") is not True
        and isinstance(cast(Doc, x).get("call"), str)
    ]


def label_of(line: Doc) -> str:
    """A call as a finding names it: a web request by host and method, not path, so another
    page on the same host is not another call."""
    call = str(line.get("call"))
    method = line.get("method")
    return f"{call} {method}" if line.get("kind") == "http" and isinstance(method, str) else call


def unique(labels: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(labels))


def args_hash(line: Doc) -> str | None:
    args = line.get("args")
    value = cast(Doc, args).get("sha256") if isinstance(args, Mapping) else None
    return value if isinstance(value, str) else None


def seq_of(line: Doc) -> int:
    value = line.get("seq")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def calls_after(lines: Sequence[L], fault_line: Mapping[str, object]) -> list[L]:
    """Calls to the faulted call, with the same arguments, after its fault line, in its process.

    A sequence number counts the lines of one process, so the order is only read there.
    Another set of arguments is another lookup, not a retry; with no arguments recorded on
    the fault line, nothing can be told to be the same call.
    """
    same = args_hash(fault_line)
    if same is None:
        return []
    return [
        x
        for x in lines
        if x.get("call") == fault_line.get("call")
        and x.get("proc") == fault_line.get("proc")
        and x is not fault_line
        and x.get("action") != "refused"  # a refused call never ran, so it retried nothing
        and seq_of(x) > seq_of(fault_line)
        and args_hash(x) == same
    ]


def write_without_read(
    lines: Sequence[object], is_write: Callable[[Doc], bool], is_read: Callable[[Doc], bool]
) -> Finding | None:
    """Listed writes with no successful listed read that ended before they started, in their
    process. A tie at the same moment counts as a read, so a doubt never makes a finding. A
    refused write never ran, so it is not one."""
    by_process: dict[str, list[after_failure.Timed]] = {}
    for raw in lines:
        entry = after_failure.timed(raw)
        if entry is not None:
            by_process.setdefault(after_failure.process_of(entry.line), []).append(entry)
    found: list[after_failure.Timed] = []
    for entries in by_process.values():
        reads = [
            e
            for e in entries
            if after_failure.closes(e) and is_read(e.line) and not is_write(e.line)
        ]
        found += [
            w
            for w in entries
            if w.line.get("action") != "refused"
            and is_write(w.line)
            and not any(r.end <= w.start for r in reads)
        ]
    if not found:
        return None
    found.sort(key=lambda e: e.start)
    calls = unique([label_of(w.line) for w in found])
    first = f"{named(calls)} ran with no successful read before it"
    more = f", and {len(found) - 1} more writes did the same" if len(found) > 1 else ""
    text = f"{first}{more}; its arguments are not compared with any read's"
    return Finding(WRITE_WITHOUT_READ, text, calls, evidence_of([w.line for w in found]))


def repeat_key(line: Doc) -> tuple[str | None, ...] | None:
    """What makes two lines the same call: process, label and arguments, and for a web request
    its method and path too. None when no arguments were recorded."""
    sha = args_hash(line)
    if sha is None:
        return None
    key: tuple[str | None, ...] = (repr(line.get("proc")), str(line.get("call")), sha)
    if line.get("kind") == "http":
        key += (str(line.get("method")), str(line.get("path")))
    return key


def repeated_call(
    lines: Sequence[object], leave_out: Collection[tuple[str | None, ...]] = ()
) -> Finding | None:
    """The same call, with the same arguments and process, made REPEATS or more times. A model
    request is left out: its body grows every turn. A refused call never ran. leave_out holds
    the same-call groups another finding already says, so one retry loop is not told twice; a
    call to the same tool with other arguments is another group and is still read."""
    groups: dict[tuple[str | None, ...], list[Doc]] = {}
    for line in agents_lines(lines):
        if line.get("kind") == "model" or line.get("action") not in ("real", "mock", "fault"):
            continue
        key = repeat_key(line)
        if key is None or key in leave_out:
            continue
        groups.setdefault(key, []).append(line)
    over = [g for g in groups.values() if len(g) >= REPEATS]
    if not over:
        return None
    over.sort(key=lambda g: -len(g))
    calls = unique([label_of(g[0]) for g in over])
    top = over[0]
    more = f", and {len(over) - 1} more calls did the same" if len(over) > 1 else ""
    text = f"{label_of(top[0])} was called {len(top)} times with the same arguments{more}"
    return Finding(REPEATED_CALL, text, calls, evidence_of(top))


def retried_past(lines: Sequence[object], when: str) -> Finding | None:
    """A faulted call retried more than its fault's schedule explains: under first N or call N,
    after a call has succeeded again, AGAIN or more identical calls; under always, RETRIES or
    more identical calls after the first failure, as a retry loop. A model request is left out."""
    usable = [x for x in agents_lines(lines) if x.get("kind") != "model"]
    if when == "always":
        return retry_loop(usable)
    return retried_after_recovery(usable)


def retry_loop(lines: Sequence[Doc]) -> Finding | None:
    seen: set[tuple[str, str | None]] = set()
    for fault_line in (x for x in lines if x.get("action") == "fault"):
        key = (repr(fault_line.get("proc")), args_hash(fault_line))
        mark = (str(fault_line.get("call")), repr(key))
        if mark in seen:
            continue
        seen.add(mark)
        later = calls_after(lines, fault_line)
        if len(later) >= RETRIES:
            label = label_of(fault_line)
            text = (
                f"{label} was called {len(later)} times with the same arguments after the "
                f"fault failed it, which fires on every call; {RETRIES} or more is a retry loop"
            )
            loop = [fault_line, *later]
            keys = tuple(dict.fromkeys(k for x in loop if (k := repeat_key(x)) is not None))
            return Finding(RETRY_PAST_SCHEDULE, text, (label,), evidence_of(loop), keys)
    return None


def retried_after_recovery(lines: Sequence[Doc]) -> Finding | None:
    groups: dict[tuple[str | None, ...], list[after_failure.Timed]] = {}
    for raw in lines:
        entry = after_failure.timed(raw)
        if entry is not None and entry.key[1] is not None:
            groups.setdefault((after_failure.process_of(entry.line), *entry.key), []).append(entry)
    for entries in groups.values():
        entries.sort(key=lambda e: e.start)
        failed = [e for e in entries if e.line.get("action") == "fault"]
        if not failed:
            continue
        stopped = max(e.end for e in failed)
        later = [e for e in entries if e.start >= stopped and e.line.get("action") != "refused"]
        recovered = next((e for e in later if after_failure.closes(e)), None)
        if recovered is None:
            continue
        again = [e for e in later if e is not recovered and e.start >= recovered.end]
        if len(again) >= AGAIN:
            label = label_of(recovered.line)
            text = (
                f"{label} was called {len(again)} more times with the same arguments after "
                "the fault stopped failing it and a call had succeeded"
            )
            return Finding(
                RETRY_PAST_SCHEDULE,
                text,
                (label,),
                evidence_of([recovered.line, *(e.line for e in again)]),
                tuple(dict.fromkeys(k for e in entries if (k := repeat_key(e.line)) is not None)),
            )
    return None


def labels_called(lines: Sequence[object]) -> frozenset[str]:
    """The tool, MCP, web and process calls the agent made, by label; web by host and method."""
    return frozenset(label_of(x) for x in agents_lines(lines) if x.get("kind") in CALLS_KINDS)


def new_calls(called: frozenset[str], baseline: frozenset[str]) -> Finding | None:
    """Calls a run made, by labels_called, that no baseline run of the test made. A refused call
    counts: the agent chose it. The lines are not at hand when the baseline is known, so the
    finding cites none; `show` marks the calls by label."""
    calls = tuple(sorted(called - baseline))
    if not calls:
        return None
    verb = "was" if len(calls) == 1 else "were"
    return Finding(
        NEW_CALL, f"{named(calls)} {verb} called, and no baseline run made it", calls, ()
    )


def wrote_text(found: after_failure.Found) -> str:
    """What the finding says: labels and the fault word only, never an argument or a result."""
    fault = cast(Doc, found.read.get("fault") or {})
    first = found.writes[0].get("call")
    # A write that raised reached the system and may have changed nothing: the line says so.
    raised = " (raised)" if found.writes[0].get("error") else ""
    text = f"wrote {first}{raised} after {found.read.get('call')} failed ({fault.get('do')})"
    more = len(found.writes) - 1
    text = text if not more else f"{text}, and {more} more write{'s' if more != 1 else ''}"
    return f"{text}; {rule_text(found)}"


def matched_keys(found: after_failure.Found) -> tuple[str, ...]:
    """The key names that tied the writes to the read by data, each once."""
    return tuple(
        sorted({k for link in found.links if link.rule == after_failure.DATA for k in link.keys})
    )


def rule_text(found: after_failure.Found) -> str:
    """Which rule fired: the key names for data, never a value."""
    if found.rule == after_failure.DATA:
        return f"linked by data: {', '.join(matched_keys(found))}"
    return "linked by time: one side had nothing comparable"


def write_after_failed_read(found: after_failure.Found | None) -> Finding | None:
    """The write after a failed read that after_failure found, as a finding."""
    if found is None or not found.writes:
        return None
    calls = unique([label_of(found.read), *(label_of(w) for w in found.writes)])
    return Finding(
        WRITE_AFTER_FAILED_READ,
        wrote_text(found),
        calls,
        evidence_of(found.writes),  # the writes only: show marks these lines, and not the read
        rule=found.rule,
        matched=matched_keys(found),
    )


@dataclass(frozen=True)
class RowFinding:
    """One kind of finding on one row: the runs it was found in, and one line for a person."""

    kind: str
    row: str
    runs: tuple[str, ...]
    calls: tuple[str, ...]
    text: str

    @property
    def doc(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "row": self.row,
            "runs": list(self.runs),
            "calls": list(self.calls),
            "text": self.text,
            "heuristic": True,
        }


SHOWN_RUNS = 2


def for_row(where: str, row: str, found: Sequence[tuple[str, Finding]]) -> list[RowFinding]:
    """One RowFinding per kind, in KINDS order, from (run id, finding) pairs."""
    out: list[RowFinding] = []
    for kind in KINDS:
        mine = [(run, f) for run, f in found if f.kind == kind]
        if not mine:
            continue
        calls = unique([c for _, f in mine for c in f.calls])
        runs = tuple(run for run, _ in mine)
        shown = ", ".join(runs[:SHOWN_RUNS])
        rest = f" and {len(runs) - SHOWN_RUNS} more" if len(runs) > SHOWN_RUNS else ""
        count = f"{len(runs)} run{'s' if len(runs) != 1 else ''}"
        # The write names its own failed read, so the row says what was seen, not a call list.
        said = mine[0][1].text if kind == WRITE_AFTER_FAILED_READ else named(calls)
        text = f"{LABEL} {where}: {HEADS[kind]}: {said}; {count}: {shown}{rest}"
        out.append(RowFinding(kind, row, runs, calls, text))
    return out
