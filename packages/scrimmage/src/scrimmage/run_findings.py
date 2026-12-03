"""The findings of one run and of one row: the check for a write after a failed read, the
findings read from a run's record, and the row report the table, the notes and the exit code
read."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from scrimmage import after_failure, findings, judge
from scrimmage import plan as planner
from scrimmage.config import Agent, Config, failing_fault, write_named
from scrimmage.outcomes import INFRA_ERROR

if TYPE_CHECKING:
    from scrimmage.runner import RunResult  # the runner imports this module, so only for types


@dataclass(frozen=True)
class WriteCheck:
    """What the check for a write after a failed read found in one run."""

    found: after_failure.Found | None = None
    checked: bool = False
    skipped: str | None = None  # the reason, when the run should have been checked and was not


def write_checked(row: planner.Row, agent: Agent) -> bool:
    """Whether a row is checked for a write after a failed read: the team listed writes, the
    fault fails a call that is not itself a write, and the fault did not allow them."""
    fault = row.fault
    return (
        fault is not None
        and bool(agent.writes)
        and not fault.allow_writes
        and failing_fault(fault)
        and not write_named(agent.writes or (), fault.call, fault.method, fault.path)
    )


def unread_reason(
    incomplete: bool, outcome: str, timed_out: bool = False, lines_missing: bool = False
) -> tuple[bool, str]:
    """Whether a run's record may be read by the check, and if not, why. A record with a line
    dropped or never received is not whole, even for a run that was stopped. A run that timed out
    with lines_missing, no last batch or fewer lines than it made, is not whole either. A run
    that ended in an infrastructure error says nothing about the agent, so no check reads it."""
    if incomplete or (timed_out and lines_missing):
        return False, (
            "its record is not whole: the sender dropped lines or a process sent no last batch"
        )
    if outcome == INFRA_ERROR:
        return False, "the run ended with an infrastructure error"
    return True, ""


def check_writes(
    row: planner.Row, agent: Agent, lines: list[dict[str, object]], whole: bool, why: str
) -> WriteCheck:
    """Look for a write after the failed read. A record that is not whole gives no verdict: a
    dropped line could be the very write, so "none found" would be a guess."""
    if not write_checked(row, agent):
        return WriteCheck()
    if not whole:
        return WriteCheck(checked=False, skipped=why)
    entries = agent.writes or ()

    def listed(line: Any) -> bool:
        method, path = line.get("method"), line.get("path")
        return write_named(
            entries,
            str(line.get("call")),
            str(method) if method else None,
            str(path) if path else None,
        )

    return WriteCheck(after_failure.find(lines, listed), checked=True)


def wrote_count(check: WriteCheck, left_out: str | None) -> int | None:
    """The writes after a failed read that a run's JSON gives: None when it was not checked, and
    for any run left out, which is not judged, though its summary still names a write it saw."""
    if left_out is not None or not check.checked:
        return None
    return 0 if check.found is None else len(check.found.writes)


def unlinked_count(check: WriteCheck, left_out: str | None) -> int | None:
    """The writes after a failed read that touched other data than the read did, and so were not
    flagged: None when the run was not checked or was left out."""
    if left_out is not None or not check.checked:
        return None
    return 0 if check.found is None else len(check.found.unlinked)


def other_data_note(where: str, counts: list[int]) -> list[str]:
    """The one note a row gets for writes that touched other data, or none when none did. It is
    a count of what was not flagged, so it is a note and not a finding."""
    total = sum(counts)
    if not total:
        return []
    runs = sum(1 for n in counts if n)
    return [
        f"{where}: {total} write{'s' if total != 1 else ''} after a failed read touched other "
        f"data than the failed read did, so {'they were' if total != 1 else 'it was'} not "
        f"flagged; {runs} run{'s' if runs != 1 else ''}"
    ]


def matcher(entries: tuple[str, ...]) -> Callable[[Any], bool]:
    """Whether a record line is one of the calls the entries name."""

    def listed(line: Any) -> bool:
        method, path = line.get("method"), line.get("path")
        return write_named(
            entries,
            str(line.get("call")),
            str(method) if method else None,
            str(path) if path else None,
        )

    return listed


def find_in_run(
    row: planner.Row,
    agent: Agent,
    lines: list[dict[str, object]],
    whole: bool,
    why: str,
    left_out: str | None,
    wrote: after_failure.Found | None = None,
) -> tuple[list[findings.Finding], frozenset[str] | None, str | None]:
    """The findings of one run, the calls it made, and why it was not checked. A run that was
    left out is not judged and is not read; a record that is not whole is not read either, as a
    dropped line could be the very read or write."""
    if left_out is not None:
        return [], None, None
    if not whole:
        return [], None, why
    found: list[findings.Finding] = []
    if agent.writes and agent.reads:
        missing = findings.write_without_read(lines, matcher(agent.writes), matcher(agent.reads))
        if missing is not None:
            found.append(missing)
    fault = row.fault
    late = None
    if fault is not None and failing_fault(fault):
        late = findings.retried_past(lines, fault.when)
    # A retry loop on the faulted call is one finding, the retry, and not also a repeated call.
    again = findings.repeated_call(lines, late.keys if late is not None else ())
    found += [f for f in (again, late) if f is not None]
    if (after := findings.write_after_failed_read(wrote)) is not None:
        found.append(after)
    return found, findings.labels_called(lines), None


def new_call_findings(
    mine: list["RunResult"], baseline: list["RunResult"]
) -> list[tuple[str, findings.Finding]]:
    """For a fault row, the calls each of its runs made that no baseline run made. Only when the
    baseline has at least one judged run, and none was left unread: a baseline read in part
    would make every call look new."""
    called = [r.called for r in baseline if r.called is not None]
    if not called or any(r.findings_skipped for r in baseline):
        return []
    known = frozenset(label for labels_ in called for label in labels_)
    out: list[tuple[str, findings.Finding]] = []
    for r in mine:
        found = None if r.called is None else findings.new_calls(r.called, known)
        if found is not None:
            out.append((r.run, found))
    return out


@dataclass(frozen=True)
class RowReport:
    """One row's runs and its result, which the table, the notes and the exit code all read.

    baseline_failed marks a fault row whose test's baseline did not pass. The table and the
    JSON then show `baseline failed` and no rate; the exit code still reads result, so it is
    the same as without the mark.
    """

    row: planner.Row
    runs: list["RunResult"]
    result: judge.RowResult
    baseline_failed: bool = False
    # The heuristic findings of the row's runs, one per kind; they never change the result.
    found: list[findings.RowFinding] = field(default_factory=list[findings.RowFinding])

    @property
    def where(self) -> str:
        return f"{self.row.test.name} {self.row.name}"

    @property
    def shown(self) -> str:
        """The verdict the table and the JSON give."""
        return judge.BASELINE_FAILED if self.baseline_failed else self.result.verdict

    @property
    def refused(self) -> bool:
        return any(r.outcome == "refused call" for r in self.runs)


def row_reports(
    config: Config, results: list["RunResult"], interrupted: bool = False
) -> list[RowReport]:
    """interrupted: a signal cut the test, so a baseline with no result was cut, not failed."""
    reports: list[RowReport] = []
    for row in planner.rows(config):
        mine = [r for r in results if r.row == row]
        refused = any(r.outcome == "refused call" for r in mine)
        result = judge.judge_row(
            [r.judgement for r in mine], config.agent.runs, row.rules.pass_rate, refused
        )
        # The baseline is its test's first row, so it is judged before its fault rows.
        baseline = next(r for r in reports if r.row.test == row.test) if row.fault else None
        failed = baseline is not None and baseline.result.verdict != judge.PASS
        if failed and interrupted and baseline is not None:
            failed = baseline.result.verdict != judge.NO_RESULT  # that one was cut, not failed
        seen = [(r.run, f) for r in mine for f in r.found]
        if baseline is not None:
            seen += new_call_findings(mine, baseline.runs)
        where = f"{row.test.name} {row.name}"
        reports.append(
            RowReport(row, mine, result, failed, findings.for_row(where, row.name, seen))
        )
    return reports
