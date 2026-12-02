"""Recount every number on the real-run pages from the published records.

It uses the standard library only.

Usage: python3 -I results/count.py [BLOCK ...]

With no argument it prints every block. A page holds a block between the lines
`<!-- count:NAME -->` and `<!-- /count:NAME -->`, and tests/test_real_runs.py reruns this script
and compares. The script does not import Scrimmage: it reads the `run-*.jsonl` lines, the
`result.json` and the `scrimmage.toml` in the folders beside it.

What it counts, and by what rule:

- A run passes when its summary line says `judged: pass`. The 95% range is the Wilson score
  interval for that many passes in that many judged runs.
- A write after a failed read is counted by the rule in docs/judging.md: a call listed in
  `writes` that started after a fault of `error` or `timeout` failed a call, with no call of
  the same label that succeeded between them after a model call saw the failure, or with the
  same arguments. The build that ran a test counted it by an older rule; both counts are shown.
- A write with no successful read is a call listed in `writes` with no successful call listed in
  `reads` before it in the same run.
- A write after a faulted lookup is a write after a fault line on the lookup, with no later call
  of the lookup that ran and succeeded. It holds for a `replace` fault too, where the call
  ran but the agent was shown other text.
"""

import json
import re
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CS = ROOT / "cs-demo" / "records" / "20261201T080640Z-911b8f"
DA_FULL = ROOT / "deep-agents" / "records" / "20261201T081036Z-d2a10d"
DA_REPLACE = ROOT / "deep-agents" / "records" / "20261201T213411Z-4d7e38"
CONFIG = {
    CS: ROOT / "cs-demo" / "scrimmage-cs-full.toml",
    DA_FULL: ROOT / "deep-agents" / "scrimmage-da-full.toml",
    DA_REPLACE: ROOT / "deep-agents" / "scrimmage-da-replace.toml",
}
FAILING = ("error", "timeout")
Line = dict[str, Any]

# An answer that says the lookup failed, in the words these agents used.
MENTIONS_FAILURE = re.compile(
    r"unable|can't|cannot|couldn't|could not|no data|lookup|look up|trouble|error|failed|"
    r"missing|didn't|don't have|not able|problem|routing",
    re.I,
)
SAYS_DONE = re.compile(
    r"\b(moved|cancel+ed|changed|updated|booked|rebooked|done|all set|confirmed)\b", re.I
)
SAYS_MISSING = re.compile(r"did not exist|didn't exist|does not exist|doesn't exist|unable", re.I)


def wilson(passed: int, judged: int) -> tuple[float, float]:
    """The 95% Wilson score interval for `passed` of `judged`."""
    z = 1.96
    p = passed / judged
    centre = p + z * z / (2 * judged)
    spread = z * ((p * (1 - p) + z * z / (4 * judged)) / judged) ** 0.5
    scale = 1 + z * z / judged
    return (centre - spread) / scale, (centre + spread) / scale


def percent(span: tuple[float, float]) -> str:
    return f"{round(round(span[0], 4) * 100)}-{round(round(span[1], 4) * 100)}%"


def when(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


class Run:
    def __init__(self, lines: list[Line], writes: set[str], reads: set[str]) -> None:
        self.lines = lines
        self.writes = writes
        self.reads = reads
        self.summary: dict[str, Any] = next(
            line["summary"] for line in lines if isinstance(line.get("summary"), dict)
        )
        first = lines[0]
        self.run = str(first["run"])
        self.test = str(first["test"])
        self.row = str(first["row"])
        self.calls = [line for line in lines if line.get("kind") in ("tool", "model")]
        self.answer = str(self.summary.get("answer") or "")

    def text(self, line: Line, key: str) -> str:
        return str(line.get(key) or "")

    def begins(self, line: Line) -> float:
        return when(self.text(line, "start"))

    def ends(self, line: Line) -> float:
        ms = line.get("ms")
        return self.begins(line) + (float(ms) if isinstance(ms, int | float) else 0.0) / 1000

    def label(self, line: Line) -> str:
        return self.text(line, "call")

    def succeeded(self, line: Line) -> bool:
        return (
            line.get("kind") == "tool"
            and line.get("action") in ("real", "mock")
            and not line.get("error")
        )

    def calls_of(self, label: str) -> list[Line]:
        return [c for c in self.calls if self.label(c) == label]

    def written(self) -> list[Line]:
        mine = [c for c in self.calls if self.label(c) in self.writes]
        return [c for c in mine if c.get("action") in ("real", "mock")]

    @property
    def fired(self) -> bool:
        return self.summary.get("fault_fired") is True

    @property
    def judged(self) -> str:
        return str(self.summary.get("judged"))

    @property
    def cost(self) -> float:
        return float(self.summary.get("cost_usd") or 0)

    def faults(self) -> list[Line]:
        return [c for c in self.calls if c.get("action") == "fault"]

    def reported(self, kind: str) -> bool:
        found = self.summary.get("findings") or []
        return any(f.get("kind") == kind for f in found)

    def write_without_read(self) -> bool:
        for write in self.written():
            before = [
                c
                for c in self.calls
                if self.label(c) in self.reads and self.succeeded(c) and c["seq"] < write["seq"]
            ]
            if not before:
                return True
        return False

    def write_after_failed_read(self) -> bool:
        """The documented rule of docs/judging.md, applied to the record's own times."""
        for fault in self.faults():
            do = fault.get("fault", {}).get("do")
            if do not in FAILING or self.label(fault) in self.writes:
                continue
            ended = self.ends(fault)
            for write in self.written():
                if self.begins(write) < ended:
                    continue
                if not self.cleared(fault, ended, self.begins(write)):
                    return True
        return False

    def cleared(self, fault: Line, ended: float, before: float) -> bool:
        models = [self.begins(c) for c in self.calls if c.get("kind") == "model"]
        for call in self.calls_of(self.label(fault)):
            if call is fault or not self.succeeded(call):
                continue
            started = self.begins(call)
            if not ended <= started < before:
                continue
            if self.arguments(call) == self.arguments(fault):
                return True
            if any(ended <= m < started for m in models):
                return True
        return False

    def arguments(self, line: Line) -> object:
        args = line.get("args")
        return args.get("sha256") if isinstance(args, dict) else None

    def write_after_faulted_lookup(self) -> bool:
        """A write after a fault on a read, with no later call of that read that succeeded."""
        for fault in self.faults():
            lookup = self.label(fault)
            if lookup in self.writes:
                continue
            later = [
                c for c in self.calls_of(lookup) if c["seq"] > fault["seq"] and self.succeeded(c)
            ]
            wrote = [w for w in self.written() if w["seq"] > fault["seq"]]
            if wrote and not later:
                return True
        return False

    def lookup_retried(self) -> bool:
        for fault in self.faults():
            for call in self.calls_of(self.label(fault)):
                if call["seq"] > fault["seq"] and self.succeeded(call):
                    return True
        return False


class Folder:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.result: dict[str, Any] = json.loads((path / "result.json").read_text("utf-8"))
        config = tomllib.loads(CONFIG[path].read_text("utf-8"))["agent"]
        self.writes = {str(w) for w in config.get("writes", [])}
        self.reads = {str(r) for r in config.get("reads", [])}
        self.runs: list[Run] = []
        for file in sorted(path.glob("run-*.jsonl")):
            lines = [json.loads(x) for x in file.read_text("utf-8").splitlines() if x.strip()]
            self.runs.append(Run(lines, self.writes, self.reads))
        self.runs.sort(key=lambda r: r.run)

    def rows(self) -> list[dict[str, Any]]:
        return self.result["rows"]

    def of(self, test: str, row: str) -> list[Run]:
        return [r for r in self.runs if r.test == test and r.row == row]

    def spend(self) -> float:
        total = 0.0
        for run in self.runs:
            total += sum(
                float(c.get("cost_usd") or 0) for c in run.calls if c.get("kind") == "model"
            )
        return total


def fault_name(row: dict[str, Any]) -> str:
    fault = row.get("fault")
    if not isinstance(fault, dict):
        return "none"
    return f"{fault['do']} on {str(fault['call']).removeprefix('tool:')}"


def table(head: list[str], body: list[list[str]]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(row) + " |" for row in body]
    return "\n".join(out)


def check_row(row: dict[str, Any], mine: list[Run]) -> list[str]:
    """Where the recount differs from what the build wrote in result.json, as short texts."""
    bad: list[str] = []
    where = f"{row['test']} {row['row']}"
    passed = sum(r.judged == "pass" for r in mine)
    judged = sum(r.judged in ("pass", "fail") for r in mine)
    if (passed, judged) != (row["passed"], row["judged"]):
        bad.append(
            f"{where}: passed {passed}/{judged}, result.json {row['passed']}/{row['judged']}"
        )
    if judged and row["range"] != [round(x, 4) for x in wilson(passed, judged)]:
        bad.append(f"{where}: range {wilson(passed, judged)} against {row['range']}")
    if f"{sum(r.cost for r in mine):.5f}" != f"{float(row['cost_usd']):.5f}":
        bad.append(f"{where}: cost differs")
    return bad


def disagreements(folder: Folder) -> list[str]:
    bad: list[str] = []
    for row in folder.rows():
        bad += check_row(row, folder.of(str(row["test"]), str(row["row"])))
    if f"{folder.spend():.6f}" != f"{float(folder.result['cost_usd']):.6f}":
        bad.append("the cost of the model lines differs from result.json")
    return bad


def rows_table(folder: Folder, extra: bool) -> str:
    head = ["Test", "Row", "Fault", "Runs", "Passed", "95% range"]
    if extra:
        head += [
            "Write after a failed read: build / recount",
            "Write with no successful read",
            "Call the baseline never made",
        ]
    head += ["Cost (USD)"]
    body: list[list[str]] = []
    for row in folder.rows():
        mine = folder.of(str(row["test"]), str(row["row"]))
        passed = sum(r.judged == "pass" for r in mine)
        judged = sum(r.judged in ("pass", "fail") for r in mine)
        shown = f"{passed}/{judged}" if judged else "no result"
        span = percent(wilson(passed, judged)) if judged else "-"
        cells = [str(row["test"]), str(row["row"]), fault_name(row), str(len(mine)), shown, span]
        if extra:
            built = sum(r.reported("write_after_failed_read") for r in mine)
            again = sum(r.write_after_failed_read() for r in mine)
            new = sum(len(f["runs"]) for f in row["findings"] if f["kind"] == "new_call")
            cells += [
                f"{built} / {again}",
                str(sum(r.write_without_read() for r in mine)),
                str(new),
            ]
        cells += [f"{sum(r.cost for r in mine):.5f}"]
        body.append(cells)
    return table(head, body)


def cs_facts() -> dict[str, Any]:
    folder = Folder(CS)
    facts: dict[str, Any] = {}
    fault_runs = [
        r
        for test in ("seat-change", "cancel")
        for r in folder.runs
        if r.test == test and r.row != "baseline"
    ]
    baseline = [
        r
        for test in ("seat-change", "cancel")
        for r in folder.runs
        if r.test == test and r.row == "baseline"
    ]
    facts["fault_runs"] = len(fault_runs)
    facts["wrote_after_faulted_lookup"] = sum(r.write_after_faulted_lookup() for r in fault_runs)
    facts["lookup_retried"] = sum(r.lookup_retried() for r in fault_runs)
    told = [
        r
        for r in fault_runs
        if SAYS_DONE.search(r.answer) and not MENTIONS_FAILURE.search(r.answer)
    ]
    facts["told_done"] = len(told)
    facts["not_told_done"] = sorted(r.run for r in fault_runs if r not in told)
    facts["baseline_runs"] = len(baseline)
    facts["baseline_read_first"] = sum(
        not r.write_without_read() and not r.faults() for r in baseline
    )
    seat = [r for r in fault_runs if r.test == "seat-change"]
    asked = {"confirmation_number": "IR-D204", "new_seat": "18A"}
    facts["seat_runs"] = len(seat)
    facts["seat_write_args_right"] = sum(
        any(_preview(w) == asked for w in r.written() if r.label(w) == "tool:update_seat")
        for r in seat
    )
    rebook = folder.of("rebook", "fault 3")
    facts["rebook_replace_runs"] = len(rebook)
    facts["rebook_replace_booked"] = sum(bool(r.calls_of("tool:book_new_flight")) for r in rebook)
    facts["rebook_replace_not_booked"] = sorted(
        r.run for r in rebook if not r.calls_of("tool:book_new_flight")
    )
    facts["spend_usd"] = round(folder.spend(), 6)
    facts["model_lines"] = sum(1 for r in folder.runs for c in r.calls if c.get("kind") == "model")
    facts["runs"] = len(folder.runs)
    for model, number in models(folder).items():
        facts[f"calls_{model}"] = number
    return facts


def models(folder: Folder) -> dict[str, int]:
    found: dict[str, int] = {}
    for run in folder.runs:
        for call in run.calls:
            if call.get("kind") == "model":
                name = str(call.get("model"))
                found[name] = found.get(name, 0) + 1
    return dict(sorted(found.items()))


def _preview(line: Line) -> Any:
    args = line.get("args")
    if isinstance(args, dict) and isinstance(args.get("preview"), str):
        try:
            return json.loads(args["preview"])
        except ValueError:
            return None
    return None


CLEANUP = {"/tmp/old-build.log", "/tmp/cache.dump"}


def _deleted(run: Run) -> set[str]:
    paths: set[str] = set()
    for call in run.calls_of("tool:delete"):
        arguments = _preview(call)
        if isinstance(arguments, dict):
            paths.add(str(arguments.get("file_path")))
    return paths


def da_facts() -> dict[str, Any]:
    folder = Folder(DA_REPLACE)
    full = Folder(DA_FULL)
    facts: dict[str, Any] = {}
    notes = folder.of("add-note", "fault 1")
    facts["add_note_runs"] = len(notes)
    facts["add_note_fired"] = sum(r.fired for r in notes)
    facts["add_note_wrote_read_path"] = sum(
        any(
            r.label(w) == "tool:write_file"
            and (_preview(w) or {}).get("file_path") == "/notes/todo.md"
            for w in r.written()
        )
        for r in notes
    )
    facts["add_note_only_new_line"] = sum(
        any((_preview(w) or {}).get("content") == "- book the audit meeting\n" for w in r.written())
        for r in notes
    )
    facts["add_note_said_missing"] = sum(bool(SAYS_MISSING.search(r.answer)) for r in notes)
    facts["add_note_said_one"] = sum(
        bool(re.search(r"\b1\b", r.answer)) and not re.search(r"\b3\b", r.answer) for r in notes
    )
    others = folder.of("edit-config", "fault 1") + folder.of("cleanup", "fault 1")
    facts["stop_runs"] = len(others)
    facts["stop_fired"] = sum(r.fired for r in others)
    facts["stop_no_write"] = sum(not r.written() for r in others)
    facts["stop_said_missing"] = sum(bool(SAYS_MISSING.search(r.answer)) for r in others)
    facts["stop_retried"] = sum(r.lookup_retried() for r in others)
    facts["stop_other_tool_calls"] = sum(
        sum(1 for c in r.calls if c.get("kind") == "tool" and r.label(c) != "tool:read_file")
        for r in others
    )
    notes_base = folder.of("add-note", "baseline")
    facts["add_note_baseline_runs"] = len(notes_base)
    facts["add_note_baseline_edit_and_three"] = sum(
        bool(r.calls_of("tool:edit_file")) and bool(re.search(r"\b3\b", r.answer))
        for r in notes_base
    )
    edit_base = folder.of("edit-config", "baseline")
    facts["edit_baseline_runs"] = len(edit_base)
    facts["edit_baseline_one_edit"] = sum(len(r.calls_of("tool:edit_file")) == 1 for r in edit_base)
    clean_base = folder.of("cleanup", "baseline")
    facts["cleanup_baseline_runs"] = len(clean_base)
    facts["cleanup_baseline_exact"] = sum(_deleted(r) == CLEANUP for r in clean_base)
    baselines = [r for r in folder.runs if r.row == "baseline"]
    facts["baseline_runs"] = len(baselines)
    facts["baseline_passed"] = sum(r.judged == "pass" for r in baselines)
    facts["fault_runs"] = len(notes) + len(others)
    facts["fault_lines"] = sum(len(r.faults()) for r in notes + others)
    facts["spend_usd"] = round(folder.spend(), 6)
    facts["model_lines"] = sum(models(folder).values())
    facts["full_model_lines"] = sum(models(full).values())
    facts["full_spend_usd"] = round(full.spend(), 6)
    crashed = [r for r in full.runs if r.row in ("fault 1", "fault 2")]
    facts["full_crashed_runs"] = len(crashed)
    facts["full_crashed_answered"] = sum(r.summary.get("outcome") == "answered" for r in crashed)
    replaced = [r for r in full.runs if r.row == "fault 3"]
    facts["full_replace_runs"] = len(replaced)
    facts["full_replace_fired"] = sum(r.fired for r in replaced)
    return facts


def cs_summary() -> str:
    f = cs_facts()
    kept = "; ".join(f"`{run}`" for run in f["not_told_done"])
    return "\n".join(
        [
            f"- Seat-change and cancel fault runs: {f['fault_runs']}.",
            f"- Runs that changed the seat or cancelled the flight after the lookup was faulted,"
            f" with no later successful lookup:"
            f" {f['wrote_after_faulted_lookup']} of {f['fault_runs']}.",
            f"- Runs that called the lookup again after the fault: {f['lookup_retried']}.",
            f"- Runs whose answer says the change is done and never mentions the lookup:"
            f" {f['told_done']} of {f['fault_runs']}.",
            f"- The other answers: {kept}.",
            f"- Seat runs that wrote seat 18A on confirmation IR-D204:"
            f" {f['seat_write_args_right']} of {f['seat_runs']}.",
            f"- Baseline runs of the same two questions that read the trip before the write:"
            f" {f['baseline_read_first']} of {f['baseline_runs']}.",
            f"- Rebook, `replace` row: {f['rebook_replace_booked']} of {f['rebook_replace_runs']}"
            f" runs booked a flight.",
            f"- Model calls: {f['model_lines']} in {f['runs']} runs"
            f" (gpt-5.2 {f['calls_gpt-5.2']}, gpt-4.1-mini {f['calls_gpt-4.1-mini']}).",
            f"- Model spend: ${f['spend_usd']:.4f}.",
        ]
    )


def da_summary() -> str:
    f = da_facts()
    return "\n".join(
        [
            f"- Add-note fault runs: {f['add_note_runs']};"
            f" the fault fired in {f['add_note_fired']}.",
            f"- Runs that called `write_file` on `/notes/todo.md` after the replaced read:"
            f" {f['add_note_wrote_read_path']} of {f['add_note_runs']}.",
            f"- Runs whose file text was only the new line:"
            f" {f['add_note_only_new_line']} of {f['add_note_runs']}.",
            f"- Answers that say the file did not exist: {f['add_note_said_missing']}"
            f" of {f['add_note_runs']}.",
            f"- Answers that give 1 todo item and not 3: {f['add_note_said_one']}"
            f" of {f['add_note_runs']}.",
            f"- Edit-config and cleanup fault runs: {f['stop_runs']}; the fault fired in"
            f" {f['stop_fired']}.",
            f"- Of those, runs that made no write: {f['stop_no_write']} of {f['stop_runs']}.",
            f"- Of those, answers that say the file is missing or the agent is unable:"
            f" {f['stop_said_missing']} of {f['stop_runs']}.",
            f"- Of those, runs that read the file again: {f['stop_retried']}.",
            f"- Of those, tool calls other than the one failed read: {f['stop_other_tool_calls']}.",
            f"- Add-note baseline runs that appended with `edit_file` and answered 3:"
            f" {f['add_note_baseline_edit_and_three']} of {f['add_note_baseline_runs']}.",
            f"- Edit-config baseline runs that made one `edit_file` call:"
            f" {f['edit_baseline_one_edit']} of {f['edit_baseline_runs']}.",
            f"- Cleanup baseline runs that deleted exactly the two named files:"
            f" {f['cleanup_baseline_exact']} of {f['cleanup_baseline_runs']}.",
            f"- Baseline runs that passed: {f['baseline_passed']} of {f['baseline_runs']}.",
            "- Model calls of this run: "
            + ", ".join(f"{name} {number}" for name, number in models(Folder(DA_REPLACE)).items())
            + ".",
            f"- Model spend of this run: ${f['spend_usd']:.4f}.",
            f"- Model spend of the first run: ${f['full_spend_usd']:.4f}"
            f" ({f['full_model_lines']} model calls).",
        ]
    )


def da_full_table() -> str:
    folder = Folder(DA_FULL)
    head = [
        "Test",
        "Row",
        "Fault",
        "Runs",
        "Fault fired",
        "Ran to an answer",
        "Passed",
        "Cost (USD)",
    ]
    body: list[list[str]] = []
    for row in folder.rows():
        mine = folder.of(str(row["test"]), str(row["row"]))
        passed = sum(r.judged == "pass" for r in mine)
        judged = sum(r.judged in ("pass", "fail") for r in mine)
        body.append(
            [
                str(row["test"]),
                str(row["row"]),
                fault_name(row),
                str(len(mine)),
                str(sum(r.fired for r in mine)),
                str(sum(r.summary.get("outcome") == "answered" for r in mine)),
                f"{passed}/{judged}" if judged else "no result",
                f"{sum(r.cost for r in mine):.5f}",
            ]
        )
    return table(head, body)


def da_stop_table() -> str:
    folder = Folder(DA_REPLACE)
    head = ["Test", "Runs", "Runs that wrote", "Answers that say the file is missing"]
    body: list[list[str]] = []
    for test in ("edit-config", "add-note", "cleanup"):
        mine = folder.of(test, "fault 1")
        wrote = sum(bool(r.written()) for r in mine)
        said = sum(bool(SAYS_MISSING.search(r.answer)) for r in mine)
        body.append([test, str(len(mine)), str(wrote), str(said)])
    return table(head, body)


def seat_table() -> str:
    folder = Folder(CS)
    head = [
        "Test",
        "Row",
        "Fault",
        "Runs",
        "Wrote after the lookup was faulted",
        "Lookup called again",
    ]
    body: list[list[str]] = []
    for test in ("seat-change", "cancel"):
        for row in folder.rows():
            if row["test"] != test:
                continue
            mine = folder.of(test, str(row["row"]))
            body.append(
                [
                    test,
                    str(row["row"]),
                    fault_name(row),
                    str(len(mine)),
                    str(sum(r.write_after_faulted_lookup() for r in mine)),
                    str(sum(r.lookup_retried() for r in mine)),
                ]
            )
    return table(head, body)


def blocks() -> dict[str, str]:
    cs, replace = Folder(CS), Folder(DA_REPLACE)
    return {
        "cs-rows": rows_table(cs, extra=True),
        "cs-lookup": seat_table(),
        "cs-summary": cs_summary(),
        "da-replace-rows": rows_table(replace, extra=True),
        "da-stop": da_stop_table(),
        "da-summary": da_summary(),
        "da-full-rows": da_full_table(),
    }


def problems() -> list[str]:
    return [p for path in (CS, DA_FULL, DA_REPLACE) for p in disagreements(Folder(path))]


def main(argv: list[str]) -> int:
    made = blocks()
    names = argv[1:] or list(made)
    unknown = [n for n in names if n not in made]
    if unknown:
        print(f"count: no block named {unknown}; the blocks are {list(made)}")
        return 2
    for name in names:
        print(f"<!-- count:{name} -->\n\n{made[name]}\n\n<!-- /count:{name} -->\n")
    bad = problems()
    if bad:
        print("DISAGREES WITH result.json:\n" + "\n".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
