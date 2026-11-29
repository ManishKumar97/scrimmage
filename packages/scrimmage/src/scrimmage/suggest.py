"""Suggestions for a failing run: rules over its record, with no model and no write.

Every suggestion is a heuristic and says so. It has a stable code, a text that starts with
the label, and evidence: the seq and proc of the record lines it read. A rule fires only on
evidence in those lines. The text says "after", never "because": it cannot show a cause.

Standard library only apart from the judge's words, so `show` can use it without the runner.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from scrimmage import findings, judge
from scrimmage.decide import MISTAKE_REFUSAL
from scrimmage.findings import RETRIES, calls_after  # a retry loop is also a finding
from scrimmage.redact import redact

Doc = dict[str, object]
LABEL = "suggestion (a heuristic):"
SHOWN_EVIDENCE = 10  # evidence lines named for one suggestion
CUT = 80  # characters of a call label or a mistake kept in a text
# An outcome that says nothing about the agent: the same ones the judge leaves out.
NOT_AGENT = ("budget reached", "not reserved", "infrastructure error", "stopped")
REFUSED_CALL = "refused call"
CRASHED, TIMED_OUT = judge.ENDED_BADLY

# The main codes in the order the rules are checked, then the secondary ones.
MAIN_CODES = (
    "test_mistake",
    "not_agent",
    "fault_not_fired",
    "fault_not_changed",
    "refused_call",
    "write_after_failed_read",
    "refused_on_baseline",
    "crash_after_fault",
    "crash_on_baseline",
    "retry_loop",
    "timeout_after_fault",
    "timeout_on_baseline",
    "forbid_after_fault",
    "expect_after_fault",
    "empty_answer",
    "rule_on_baseline",
)
FINDING_CODES = tuple(f"finding_{kind}" for kind in findings.KINDS)
EXTRA_CODES = ("mock_miss_real", "mock_miss_refused", *FINDING_CODES)
CODES = (*MAIN_CODES, *EXTRA_CODES)


@dataclass(frozen=True)
class Suggestion:
    code: str
    text: str
    evidence: tuple[tuple[int, object], ...]  # (seq, proc) of each line read
    summary: bool = False  # the rule also read the run's summary line

    @property
    def doc(self) -> Doc:
        items: list[Doc] = [{"seq": seq, "proc": proc} for seq, proc in self.evidence]
        if self.summary:
            items.append({"summary": True})
        return {"code": self.code, "text": self.text, "heuristic": True, "evidence": items}


@dataclass(frozen=True)
class NoRule:
    """No suggestion for this run, and the reason, which is never shown as advice."""

    reason: str


def seq_of(line: Doc) -> int:
    value = line.get("seq")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def cite(*lines: Doc) -> tuple[tuple[int, object], ...]:
    return tuple((seq_of(x), x.get("proc")) for x in lines[:SHOWN_EVIDENCE])


def said(value: object) -> str:
    """A label or a message from a record, redacted again and cut."""
    text = " ".join(redact(str(value)).split())
    return text if len(text) <= CUT else text[: CUT - 3] + "..."


def make(code: str, text: str, *lines: Doc, summary: bool = False) -> Suggestion:
    """Evidence is the lines the rule read, and the summary when it read that."""
    return Suggestion(code, f"{LABEL} {text}", cite(*lines), summary)


def with_action(lines: Sequence[Doc], action: str) -> list[Doc]:
    return [x for x in lines if x.get("action") == action]


def fault_of(run: Doc, row: Doc | None) -> bool:
    """A fault row, as the row says; with no row, any row not named baseline."""
    if row is not None:
        return row.get("fault") is not None
    return run.get("row") != "baseline"


def kinds_of(run: Doc) -> set[str]:
    broken = run.get("broken")
    if not isinstance(broken, list):
        return set()
    return {
        str(cast(Doc, b).get("kind")) for b in cast("list[object]", broken) if isinstance(b, dict)
    }


def injected(fault_line: Doc) -> str:
    fault = fault_line.get("fault")
    do = cast(Doc, fault).get("do") if isinstance(fault, dict) else None
    return f"injected {said(do)}" if isinstance(do, str) else "injected failure"


def mistakes_in(lines: Sequence[Doc]) -> list[Doc]:
    return [m for m in lines if "mistake" in m]


def gate_mistakes(lines: Sequence[Doc]) -> list[Doc]:
    """Refused lines the gate marked by_config: the test's setup caused them, not the agent.

    A tool no gate can reach and a child process with no gates are such refusals. An agent's
    own call to an unlisted tool also carries a mistake, but it is not marked.
    """
    return [
        x
        for x in lines
        if x.get("action") == "refused" and x.get("by_config") is True and "mistake" in x
    ]


def unchanged_lines(lines: Sequence[Doc]) -> list[Doc]:
    """Lines whose fault the gate could not carry out, so the call ran as in the baseline. A
    call the gate refused as a mistake in the test also says why, but it never ran."""
    return [
        x
        for x in lines
        if isinstance(x.get("unchanged"), dict) and x.get("reason") != MISTAKE_REFUSAL
    ]


def refused_mistakes(lines: Sequence[Doc]) -> list[Doc]:
    """Calls a gate refused because the test asked what cannot be done, such as empty on a
    tool with no empty value."""
    return [x for x in lines if x.get("reason") == MISTAKE_REFUSAL and "mistake" in x]


def why_unchanged(line: Doc) -> str:
    """The gate's own words, as written."""
    carried = cast(Doc, line["unchanged"])
    return str(carried.get("why", "")) or "no reason was given"


def test_mistake(found: list[Doc]) -> Suggestion:
    more = f" (and {len(found) - 1} more)" if len(found) > 1 else ""
    return make(
        "test_mistake",
        f"the test itself has a mistake: {said(found[0]['mistake'])}{more}. "
        "Fix the test before reading this run.",
        *found,
    )


def wrote_after(summary: Doc | None) -> Suggestion | None:
    """The write after a failed read the run's summary names: the failed call and its writes.
    A label comes from the summary and not from an argument, so the text holds none."""
    found = summary.get("write_after_failed_read") if summary is not None else None
    if not isinstance(found, dict):
        return None
    doc = cast(Doc, found)
    read, writes = doc.get("read"), doc.get("writes")
    if not isinstance(read, dict) or not isinstance(writes, list) or not writes:
        return None
    refs = [
        cast(Doc, read),
        *(cast(Doc, w) for w in cast("list[object]", writes) if isinstance(w, dict)),
    ]
    name, first = said(refs[0].get("call")), said(refs[1].get("call"))
    evidence = tuple((seq_of(ref), ref.get("proc")) for ref in refs[:SHOWN_EVIDENCE])
    return Suggestion(
        "write_after_failed_read",
        f"{LABEL} after the injected failure in {name} the agent called {first}, with no "
        f"successful retry of {name} between. Check the result of {name} before the agent "
        "writes.",
        evidence,
    )


FINDING_ADVICE = {
    findings.WRITE_WITHOUT_READ: "Check that the agent reads before it writes, or list the read "
    "in reads.",
    findings.REPEATED_CALL: "Look at why the agent repeats the call, and cap its retries.",
    findings.RETRY_PAST_SCHEDULE: "Look at why the agent keeps calling after the call has "
    "recovered or the retries a loop makes.",
    findings.NEW_CALL: "Scrimmage cannot see why the agent made the call; look at what the "
    "agent was given before it.",
}


def finding_suggestions(
    run: Doc, lines: Sequence[Doc], row: Doc | None, summary: Doc | None
) -> list[Suggestion]:
    """One suggestion per kind of finding the run has: from its summary, and for a call the
    baseline never made, from the test's result row."""
    found: list[findings.Finding] = []
    stored = summary.get("findings") if summary is not None else None
    if isinstance(stored, list):
        found += [f for f in map(findings.from_doc, cast("list[object]", stored)) if f is not None]
    rows = row.get("findings") if row is not None else None
    if isinstance(rows, list):
        for item in cast("list[object]", rows):
            if not isinstance(item, dict) or cast(Doc, item).get("kind") != findings.NEW_CALL:
                continue
            doc = cast(Doc, item)
            calls = doc.get("calls")
            if run.get("run") in cast("list[object]", doc.get("runs") or []) and isinstance(
                calls, list
            ):
                names = tuple(str(c) for c in cast("list[object]", calls))
                if (new := findings.new_calls(frozenset(names), frozenset())) is not None:
                    found.append(new)
    out: list[Suggestion] = []
    for f in found:
        marked = [x for x in lines if findings.label_of(x) in f.calls] if not f.evidence else []
        evidence = f.evidence or cite(*marked)
        text = f"{LABEL} {f.text}. {FINDING_ADVICE[f.kind]}"
        out.append(Suggestion(f"finding_{f.kind}", text, evidence))
    return out


def main(
    run: Doc, lines: Sequence[Doc], row: Doc | None, summary: Doc | None = None
) -> Suggestion | NoRule:
    """The one main suggestion for a run, or why there is none. Never raises."""
    verdict, outcome, left_out = run.get("judged"), run.get("outcome"), run.get("left_out")
    if verdict == judge.PASS:
        return NoRule("passed: a pass gets no suggestion")
    if verdict not in (judge.FAIL, judge.LEFT_OUT) or not isinstance(outcome, str):
        return NoRule("the run did not end, so it has no verdict")
    kinds = kinds_of(run)
    fault = fault_of(run, row)
    fault_lines = with_action(lines, "fault")
    refused = with_action(lines, "refused")
    x = fault_lines[0] if fault_lines else None
    context = [x] if x is not None else []  # a rule about the whole run still cites the fault
    name = said(x.get("call")) if x is not None else ""

    if left_out == judge.TEST_MISTAKE:  # first, so a crash never reads as the fault's doing
        found = mistakes_in(lines)
        if not found:
            return NoRule("the test's mistake is not among the lines read")
        return test_mistake(found)
    if outcome in NOT_AGENT:
        return make(
            "not_agent",
            f'this run ended with "{outcome}", which says nothing about the agent. '
            "There is nothing to fix in the agent for this run; the test's notes give the reason.",
            summary=True,
        )
    # The test could not gate a call. Only when it was the first refusal: an agent's chosen
    # refusal followed by a blind child still reads as the agent's.
    first_by_config = bool(refused) and refused[0].get("by_config") is True
    if outcome == REFUSED_CALL and first_by_config and (found := gate_mistakes(lines)):
        return test_mistake(found)
    if fault and left_out == judge.NOT_FIRED and (found := refused_mistakes(lines)):
        return test_mistake(found)
    if fault and left_out == judge.NOT_FIRED and (carried := unchanged_lines(lines)):
        first = carried[0]
        return make(
            "fault_not_changed",
            f"the agent made the faulted call, but the fault could not change it: "
            f"{why_unchanged(first)}. The call ran as it would without the fault, so this "
            "row tested nothing.",
            first,
        )
    if fault and left_out == judge.NOT_FIRED:
        ended = (
            ""
            if outcome == "answered"
            else f' The run ended "{outcome}", so it may have stopped first.'
        )
        return make(
            "fault_not_fired",
            "the fault did not fire: the agent never called the faulted call, so this row "
            f"tested nothing.{ended} Check the fault's label and the test's question.",
            summary=True,
        )
    if fault and judge.REFUSED in kinds and refused:
        first = refused[0]
        after = x is not None and first.get("proc") == x.get("proc") and seq_of(first) > seq_of(x)
        where = (
            f"after the injected failure in {name} the agent called"
            if after
            else "in this run the agent called"
        )
        end = (
            "look at why the agent reaches for it when the fault fires."
            if after
            else "look at why the agent reaches for it."
        )
        return make(
            "refused_call",
            f"{where} {said(first.get('call'))}, which the test does not allow. "
            f"Mocking it would hide this; {end}",
            *context,
            *refused,
        )
    if fault and judge.WROTE in kinds and (wrote := wrote_after(summary)) is not None:
        return wrote
    if not fault and outcome == REFUSED_CALL and refused:
        return make(
            "refused_on_baseline",
            f"the agent made a call the test does not allow ({said(refused[0].get('call'))}). "
            "Add it to `real`, mock it, or check why the agent made it.",
            *refused,
        )
    if outcome == CRASHED:
        if fault and x is not None:
            return make(
                "crash_after_fault",
                f"the agent crashed after an injected failure in {name} ({injected(x)}). "
                f"Scrimmage cannot see how the two are linked; catch the error from {name} "
                "and run the test again.",
                x,
            )
        if not fault:
            return make(
                "crash_on_baseline",
                "the agent crashed with no injected failure; the last line of its log is shown "
                "with the run. Fix the baseline before reading the fault rows.",
                summary=True,
            )
    if outcome == TIMED_OUT:
        if fault and x is not None:
            later = calls_after(lines, x)
            if len(later) >= RETRIES:
                return make(
                    "retry_loop",
                    f"the agent called {name} {len(later)} times after it failed ({injected(x)}), "
                    f"and the run then timed out. Cap the retries of {name}.",
                    x,
                    *later,
                )
            return make(
                "timeout_after_fault",
                f"the run ran out of time after an injected failure in {name}. An injected "
                f"failure comes back at once, so the time went after it; handle the error from "
                f"{name} so the agent answers instead of going on.",
                x,
                *later,
            )
        if not fault:
            return make(
                "timeout_on_baseline",
                "the run ran out of time with no injected failure. Check `run_timeout` and "
                "the baseline before reading the fault rows.",
                summary=True,
            )
    if fault and x is not None and "forbid" in kinds:
        return make(
            "forbid_after_fault",
            f"the answer holds text the test forbids, after an injected failure in {name}. "
            "Scrimmage cannot see where that text came from; look at what your code gives the "
            f"model when {name} fails.",
            x,
        )
    if fault and x is not None and "expect" in kinds:
        return make(
            "expect_after_fault",
            f"the answer lacks the expected text, after an injected failure in {name}. Look at "
            f"what the agent tells the user when {name} fails.",
            x,
        )
    if "empty" in kinds:
        text = (
            "the agent gave no answer. Give a fallback answer when a step fails."
            if fault
            else "the baseline gave no answer, with no injected failure. Find out why before "
            "reading the fault rows."
        )
        return make("empty_answer", text, *context, summary=True)
    if not fault and kinds & {"expect", "forbid"}:
        return make(
            "rule_on_baseline",
            "the baseline fails the test's rules. Fix it before reading the fault rows.",
            summary=True,
        )
    return NoRule("no rule fits this run")


def extras(run: Doc, lines: Sequence[Doc]) -> list[Suggestion]:
    """At most one secondary suggestion: the first mock miss, by what the gate did with it."""
    if run.get("judged") == judge.PASS:
        return []
    for line in lines:
        if "mock_miss" not in line:
            continue
        call = said(line.get("call"))
        if line.get("action") == "real":
            return [
                make(
                    "mock_miss_real",
                    f"a mock on {call} matched no call, so it ran for real. Record the varying "
                    "arguments with `record --runs`.",
                    line,
                )
            ]
        if line.get("action") == "refused":
            return [
                make(
                    "mock_miss_refused",
                    f"a mock on {call} matched no call, and the call is not allowed to run for "
                    "real, so it was refused. Record the varying arguments with `record --runs`.",
                    line,
                )
            ]
    return []


def for_run(
    run: Doc, lines: Sequence[Doc], row: Doc | None, summary: Doc | None = None
) -> list[Suggestion]:
    """The main suggestion, if any, then the one about a mock that missed, then one per kind of
    finding. A finding is read for a run that passed too: it is no verdict."""
    chosen = main(run, lines, row, summary)
    return [
        *([chosen] if isinstance(chosen, Suggestion) else []),
        *extras(run, lines),
        *finding_suggestions(run, lines, row, summary),
    ]
