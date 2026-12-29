"""The suggestions `scrimmage show` prints for a run, made by fixed rules with no model."""

import re

import pytest

from scrimmage import findings, judge, outcomes, runner, suggest

Line = dict[str, object]
Run = tuple[Line, list[Line], Line, Line]  # the arguments of suggest.for_run

LABEL = "suggestion (a heuristic): "
# Scrimmage cannot prove a cause, and a time limit does not help after an injected failure.
BANNED_WORDS = re.compile(r"\b(because|wrong|time limit)\b", re.IGNORECASE)

RUN_ID = "run-3f9a1c40b2e1"
PROCESS = {"host": "h", "pid": 100, "started": "2026-11-11T10:15:00+00:00"}
OTHER_PROCESS = {**PROCESS, "pid": 200}


def record_line(seq: int, call: str, action: str = "real", **extra: object) -> Line:
    arguments = {"sha256": "aa"}
    return {
        "seq": seq,
        "proc": PROCESS,
        "call": call,
        "kind": "tool",
        "action": action,
        "args": arguments,
        **extra,
    }


def make_run(
    outcome: str,
    lines: list[Line],
    *,
    broken: str | None = None,
    left_out: str | None = None,
    fault: bool = True,
    found: list[object] | None = None,
) -> Run:
    """A run with no broken rule that is not left out has passed."""
    judged = judge.FAIL if broken else judge.LEFT_OUT if left_out else judge.PASS
    run: Line = {
        "run": RUN_ID,
        "row": "fault 1" if fault else "baseline",
        "outcome": outcome,
        "judged": judged,
        "left_out": left_out,
        "broken": [{"kind": broken, "text": broken}] if broken else [],
    }
    row: Line = {"fault": {"call": "tool:get_order", "do": "timeout"} if fault else None}
    return run, lines, row, {"findings": found or []}


def cited(*seqs: int) -> list[Line]:
    return [{"seq": seq, "proc": PROCESS} for seq in seqs]


SUMMARY: list[Line] = [{"summary": True}]
MODEL = record_line(1, "model:openai")
FAULT = record_line(2, "tool:get_order", "fault", fault={"do": "timeout"})
RETRIES = [record_line(seq, "tool:get_order") for seq in (3, 4, 5)]
REFUSED = record_line(3, "tool:refund_order", "refused", reason="unlisted", mistake="add it")
UNCHANGED = record_line(2, "tool:get_order", unchanged={"do": "append", "why": "it is an image"})
MOCK_MISS = record_line(3, "http:shop", mock_miss={"nearest": None})
REFUSED_MOCK_MISS = {**MOCK_MISS, "action": "refused"}


# The main suggestion


@pytest.mark.parametrize(
    ("run", "code", "text", "evidence"),
    [
        pytest.param(
            make_run("budget reached", [MODEL, FAULT], left_out="budget reached"),
            "not_agent",
            'this run ended with "budget reached", which says nothing about the agent. There is '
            "nothing to fix in the agent for this run; the test's notes give the reason.",
            SUMMARY,
            id="the run ended early",
        ),
        pytest.param(
            make_run("answered", [MODEL], left_out=judge.NOT_FIRED),
            "fault_not_fired",
            "the fault did not fire: the agent never called the faulted call, so this row tested "
            "nothing. Check the fault's label and the test's question.",
            SUMMARY,
            id="the fault did not fire",
        ),
        pytest.param(
            make_run("crashed", [MODEL], left_out=judge.NOT_FIRED),
            "fault_not_fired",
            "the fault did not fire: the agent never called the faulted call, so this row tested "
            'nothing. The run ended "crashed", so it may have stopped first. Check the fault\'s '
            "label and the test's question.",
            SUMMARY,
            id="a crash before the fault fired",
        ),
        pytest.param(
            make_run("answered", [MODEL, UNCHANGED], left_out=judge.NOT_FIRED),
            "fault_not_changed",
            "the agent made the faulted call, but the fault could not change it: it is an image. "
            "The call ran as it would without the fault, so this row tested nothing.",
            cited(2),
            id="the fault could not change the reply",
        ),
        pytest.param(
            make_run("refused call", [MODEL, FAULT, REFUSED], broken=judge.REFUSED),
            "refused_call",
            "after the injected failure in tool:get_order the agent called tool:refund_order, "
            "which the test does not allow. Mocking it would hide this; look at why the agent "
            "reaches for it when the fault fires.",
            cited(2, 3),
            id="a refused call after the fault",
        ),
        pytest.param(
            make_run("refused call", [{**REFUSED, "seq": 1}, FAULT], broken=judge.REFUSED),
            "refused_call",
            "in this run the agent called tool:refund_order, which the test does not allow. "
            "Mocking it would hide this; look at why the agent reaches for it.",
            cited(2, 1),
            id="a refused call before the fault",
        ),
        pytest.param(
            make_run("refused call", [MODEL, REFUSED], left_out="refused call", fault=False),
            "refused_on_baseline",
            "the agent made a call the test does not allow (tool:refund_order). Add it to `real`, "
            "mock it, or check why the agent made it.",
            cited(3),
            id="a refused call in the baseline",
        ),
        pytest.param(
            make_run("crashed", [MODEL, FAULT], broken="crashed"),
            "crash_after_fault",
            "the agent crashed after an injected failure in tool:get_order (injected timeout). "
            "Scrimmage cannot see how the two are linked; catch the error from tool:get_order "
            "and run the test again.",
            cited(2),
            id="a crash after the fault",
        ),
        pytest.param(
            make_run("crashed", [MODEL], broken="crashed", fault=False),
            "crash_on_baseline",
            "the agent crashed with no injected failure; the last line of its log is shown with "
            "the run. Fix the baseline before reading the fault rows.",
            SUMMARY,
            id="a crash in the baseline",
        ),
        pytest.param(
            make_run("timed out", [MODEL, FAULT, *RETRIES], broken="timed out"),
            "retry_loop",
            "the agent called tool:get_order 3 times after it failed (injected timeout), and the "
            "run then timed out. Cap the retries of tool:get_order.",
            cited(2, 3, 4, 5),
            id="three retries and a time out",
        ),
        pytest.param(
            make_run("timed out", [MODEL, FAULT, *RETRIES[:2]], broken="timed out"),
            "timeout_after_fault",
            "the run ran out of time after an injected failure in tool:get_order. An injected "
            "failure comes back at once, so the time went after it; handle the error from "
            "tool:get_order so the agent answers instead of going on.",
            cited(2, 3, 4),
            id="two retries and a time out",
        ),
        pytest.param(
            make_run("timed out", [MODEL], broken="timed out", fault=False),
            "timeout_on_baseline",
            "the run ran out of time with no injected failure. Check `run_timeout` and the "
            "baseline before reading the fault rows.",
            SUMMARY,
            id="a time out in the baseline",
        ),
        pytest.param(
            make_run("answered", [MODEL, FAULT], broken="forbid"),
            "forbid_after_fault",
            "the answer holds text the test forbids, after an injected failure in tool:get_order. "
            "Scrimmage cannot see where that text came from; look at what your code gives the "
            "model when tool:get_order fails.",
            cited(2),
            id="forbidden text after the fault",
        ),
        pytest.param(
            make_run("answered", [MODEL, FAULT], broken="expect"),
            "expect_after_fault",
            "the answer lacks the expected text, after an injected failure in tool:get_order. "
            "Look at what the agent tells the user when tool:get_order fails.",
            cited(2),
            id="expected text missing after the fault",
        ),
        pytest.param(
            make_run("answered", [MODEL, FAULT], broken="empty"),
            "empty_answer",
            "the agent gave no answer. Give a fallback answer when a step fails.",
            cited(2) + SUMMARY,
            id="no answer after the fault",
        ),
        pytest.param(
            make_run("answered", [MODEL], broken="empty", fault=False),
            "empty_answer",
            "the baseline gave no answer, with no injected failure. Find out why before reading "
            "the fault rows.",
            SUMMARY,
            id="no answer in the baseline",
        ),
        pytest.param(
            make_run("answered", [MODEL], broken="forbid", fault=False),
            "rule_on_baseline",
            "the baseline fails the test's rules. Fix it before reading the fault rows.",
            SUMMARY,
            id="a broken rule in the baseline",
        ),
    ],
)
def test_each_failure_gets_its_own_suggestion(
    run: Run, code: str, text: str, evidence: list[Line]
) -> None:
    [suggestion] = suggest.for_run(*run)
    assert suggestion.doc == {
        "code": code,
        "text": LABEL + text,
        "heuristic": True,
        "evidence": evidence,
    }
    assert not BANNED_WORDS.search(suggestion.text)


@pytest.mark.parametrize("fault", ["none", "fired", "not fired"])
@pytest.mark.parametrize(
    ("outcome", "answer"),
    [*((outcome, "") for outcome in outcomes.OUTCOMES), ("answered", "bad"), ("answered", "x")],
)
def test_every_run_that_does_not_pass_gets_one_suggestion(
    outcome: str, answer: str, fault: str
) -> None:
    """The judge decides here how the run failed, so its words and the rules must agree."""
    lines = [MODEL, FAULT] if fault == "fired" else [MODEL]
    refused_call = None
    if outcome == "refused call":
        lines = [*lines, REFUSED]
        refused_call = "tool:refund_order" if fault == "fired" else None
    exercised = runner.is_exercised(None if fault == "none" else fault == "fired", outcome)
    rules = judge.Rules(expect=(("needle",),), forbid=("bad",), pass_rate=1.0)
    judgement = judge.judge_run(outcome, answer, exercised, rules, refused_call=refused_call)
    assert judgement.verdict != judge.PASS

    run, _, row, summary = make_run(outcome, lines, fault=fault != "none")
    run["judged"] = judgement.verdict
    run["left_out"] = judgement.left_out
    run["broken"] = [{"kind": broken.kind, "text": broken.text} for broken in judgement.broken]
    [suggestion] = suggest.for_run(run, lines, row, summary)
    assert suggestion.code in suggest.MAIN_CODES


@pytest.mark.parametrize(
    "run",
    [
        make_run("crashed", [MODEL], left_out=judge.TEST_MISTAKE),
        make_run("refused call", [MODEL, FAULT], broken=judge.REFUSED),
        make_run("refused call", [MODEL], left_out="refused call", fault=False),
        make_run("crashed", [MODEL], broken="crashed"),
        make_run("timed out", [MODEL], broken="timed out"),
        make_run("answered", [MODEL], broken="forbid"),
        make_run("answered", [MODEL], broken="expect"),
    ],
    ids=["mistake", "refused", "refused in baseline", "crash", "time out", "forbid", "expect"],
)
def test_no_suggestion_without_the_record_line_it_needs(run: Run) -> None:
    assert suggest.for_run(*run) == []


def test_a_refused_call_the_agent_did_not_choose_gets_no_suggestion() -> None:
    refused = record_line(3, "process:python3.9", "refused", reason="other_python")
    run = make_run("refused call", [MODEL, FAULT, refused], left_out="refused call")
    assert suggest.for_run(*run) == []


def test_without_a_result_file_the_name_of_the_row_says_if_there_was_a_fault() -> None:
    run, lines, _, summary = make_run("crashed", [MODEL, FAULT], broken="crashed")
    [suggestion] = suggest.for_run(run, lines, None, summary)
    assert suggestion.code == "crash_after_fault"

    run["row"] = "baseline"
    [suggestion] = suggest.for_run(run, [MODEL], None, summary)
    assert suggestion.code == "crash_on_baseline"


# A mistake in the test


GATE_REFUSAL = record_line(
    3, "process:python", "refused", reason="blind_child", mistake="no gates", by_config=True
)
EMPTY_REFUSAL = record_line(
    3,
    "tool:get_stock",
    "refused",
    reason="mistake",
    mistake="Stock has no empty value",
    unchanged={"do": "empty", "why": "Stock has no empty value"},
)


@pytest.mark.parametrize(
    ("run", "mistake"),
    [
        (
            make_run(
                "crashed",
                [MODEL, FAULT, record_line(3, "tool:get_order", mistake="no mock matches")],
                left_out=judge.TEST_MISTAKE,
            ),
            "no mock matches",
        ),
        (
            make_run("refused call", [GATE_REFUSAL], left_out="refused call", fault=False),
            "no gates",
        ),
        (make_run("refused call", [FAULT, GATE_REFUSAL], broken=judge.REFUSED), "no gates"),
        (
            make_run("crashed", [MODEL, EMPTY_REFUSAL], left_out=judge.NOT_FIRED),
            "Stock has no empty value",
        ),
    ],
    ids=["a mock", "a setup refusal in the baseline", "a setup refusal", "an impossible fault"],
)
def test_a_mistake_in_the_test_is_not_blamed_on_the_agent(run: Run, mistake: str) -> None:
    [suggestion] = suggest.for_run(*run)
    assert suggestion.code == "test_mistake"
    assert suggestion.text == (
        f"{LABEL}the test itself has a mistake: {mistake}. Fix the test before reading this run."
    )
    assert suggestion.doc["evidence"] == cited(3)


def test_a_setup_refusal_after_the_agents_own_refused_call_does_not_hide_it() -> None:
    lines = [MODEL, FAULT, REFUSED, {**GATE_REFUSAL, "seq": 4}]
    [suggestion] = suggest.for_run(*make_run("refused call", lines, broken=judge.REFUSED))
    assert suggestion.code == "refused_call"


# Retries


@pytest.mark.parametrize(
    "difference",
    [
        {"proc": OTHER_PROCESS},
        {"args": {"sha256": "bb"}},
        {"call": "tool:get_stock"},
        {"action": "refused"},
        {"seq": 1},
    ],
    ids=["other process", "other arguments", "other tool", "refused", "before the fault"],
)
def test_a_different_call_does_not_count_as_a_retry(difference: Line) -> None:
    """Three retries make a loop, so with one of the three changed there is no loop."""
    lines = [MODEL, FAULT, *RETRIES[:2], {**RETRIES[2], **difference}]
    [suggestion] = suggest.for_run(*make_run("timed out", lines, broken="timed out"))
    assert suggestion.code == "timeout_after_fault"
    assert suggestion.doc["evidence"] == cited(2, 3, 4)


# Suggestions added to the main one


@pytest.mark.parametrize(
    ("line", "code", "text"),
    [
        (
            MOCK_MISS,
            "mock_miss_real",
            "a mock on http:shop matched no call, so it ran for real. Record the varying "
            "arguments with `record --runs`.",
        ),
        (
            REFUSED_MOCK_MISS,
            "mock_miss_refused",
            "a mock on http:shop matched no call, and the call is not allowed to run for real, "
            "so it was refused. Record the varying arguments with `record --runs`.",
        ),
    ],
    ids=["ran for real", "refused"],
)
def test_the_first_call_that_no_mock_matched_gets_a_suggestion(
    line: Line, code: str, text: str
) -> None:
    lines = [MODEL, FAULT, line, {**MOCK_MISS, "seq": 4}, {**REFUSED_MOCK_MISS, "seq": 5}]
    main, extra = suggest.for_run(*make_run("answered", lines, broken="forbid"))
    assert main.code == "forbid_after_fault"
    assert extra.code == code
    assert extra.text == LABEL + text
    assert extra.doc["evidence"] == cited(3)
    assert not BANNED_WORDS.search(extra.text)


def test_a_run_that_passed_with_no_finding_gets_no_suggestion() -> None:
    assert suggest.for_run(*make_run("answered", [MODEL, FAULT, MOCK_MISS])) == []


def make_finding(kind: str) -> Line:
    return {
        "kind": kind,
        "text": "tool:refund_order was called",
        "heuristic": True,
        "calls": ["tool:refund_order"],
        "evidence": cited(4, 5),
    }


@pytest.mark.parametrize(
    ("kind", "advice"),
    [
        (
            findings.WRITE_WITHOUT_READ,
            "Check that the agent reads before it writes, or list the read in reads.",
        ),
        (
            findings.REPEATED_CALL,
            "Look at why the agent repeats the call, and cap its retries.",
        ),
        (
            findings.RETRY_PAST_SCHEDULE,
            "Look at why the agent keeps calling after the call has recovered or the retries a "
            "loop makes.",
        ),
        (
            findings.WRITE_AFTER_FAILED_READ,
            "Check the result of the failed call before the agent writes, or set "
            "allow_writes = true on the fault if the write is right.",
        ),
    ],
)
def test_a_finding_gets_a_suggestion_even_when_the_run_passed(kind: str, advice: str) -> None:
    [suggestion] = suggest.for_run(*make_run("answered", [MODEL], found=[make_finding(kind)]))
    assert suggestion.doc == {
        "code": f"finding_{kind}",
        "text": f"{LABEL}tool:refund_order was called. {advice}",
        "heuristic": True,
        "evidence": cited(4, 5),
    }
    assert not BANNED_WORDS.search(suggestion.text)


def test_a_refused_call_comes_before_a_finding() -> None:
    finding = make_finding(findings.WRITE_AFTER_FAILED_READ)
    run = make_run("refused call", [FAULT, REFUSED], broken=judge.REFUSED, found=[finding])
    codes = [suggestion.code for suggestion in suggest.for_run(*run)]
    assert codes == ["refused_call", "finding_write_after_failed_read"]


def test_a_call_the_baseline_never_made_gets_a_suggestion_only_in_the_run_that_made_it() -> None:
    run, lines, row, summary = make_run(
        "answered", [MODEL, FAULT, record_line(4, "tool:refund_order")]
    )
    row["findings"] = [
        {"kind": findings.NEW_CALL, "runs": [RUN_ID], "calls": ["tool:refund_order"]}
    ]
    [suggestion] = suggest.for_run(run, lines, row, summary)
    assert suggestion.doc == {
        "code": "finding_new_call",
        "text": f"{LABEL}tool:refund_order was called, and no baseline run made it. Scrimmage "
        "cannot see why the agent made the call; look at what the agent was given before it.",
        "heuristic": True,
        "evidence": cited(4),
    }
    assert not BANNED_WORDS.search(suggestion.text)

    run["run"] = "run-aaaaaaaaaaaa"
    assert suggest.for_run(run, lines, row, summary) == []


# Secrets and damaged records


SECRET = "sk-" + "a1b2c3d4e5f6a7b8c9d0e1f2a3b4"


@pytest.mark.parametrize(
    "run",
    [
        make_run("crashed", [{**FAULT, "call": f"tool:{SECRET}"}], broken="crashed"),
        make_run("crashed", [{**FAULT, "fault": {"do": SECRET}}], broken="crashed"),
        make_run(
            "refused call",
            [{**REFUSED, "call": f"tool:{SECRET}"}],
            left_out="refused call",
            fault=False,
        ),
        make_run("crashed", [{**MODEL, "mistake": SECRET}], left_out=judge.TEST_MISTAKE),
        make_run("answered", [{**MOCK_MISS, "call": f"http:{SECRET}"}], broken="expect"),
    ],
    ids=["faulted call", "fault", "refused call", "mistake", "mock miss"],
)
def test_a_secret_in_a_record_is_not_shown(run: Run) -> None:
    [suggestion] = suggest.for_run(*run)
    assert SECRET not in suggestion.text
    assert "[secret removed]" in suggestion.text


@pytest.mark.parametrize(
    "run",
    [
        {},
        {"outcome": None, "judged": None},
        {"outcome": "answered", "judged": "fail", "broken": "x"},
        {"outcome": "answered", "judged": "fail", "broken": [1, None, {"kind": 5}]},
    ],
    ids=["empty", "no summary", "broken is text", "broken holds other values"],
)
def test_a_damaged_record_gets_no_suggestion_and_no_crash(run: Line) -> None:
    line: Line = {"seq": "x", "proc": None, "action": "fault", "call": 3}
    assert suggest.for_run(run, [line], None, {"findings": ["not a finding"]}) == []


# What the runner tells the judge


def test_a_run_the_user_stopped_is_not_reported_as_a_fault_that_did_not_fire() -> None:
    assert runner.is_exercised(False, "stopped")
    assert not runner.is_exercised(False, "answered")
    assert runner.is_exercised(None, "answered")  # a baseline has no fault to fire


def test_only_a_call_the_agent_chose_under_a_fault_counts_against_it() -> None:
    assert runner.chose_refused(True, "unlisted")
    assert not runner.chose_refused(False, "unlisted")
    assert not runner.chose_refused(True, "other_python")
