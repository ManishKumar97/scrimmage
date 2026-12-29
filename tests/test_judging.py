"""How Scrimmage judges answers. The rules, the pass rate, the report table and the exit code."""

import dataclasses
import io
import json
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from conftest import (
    ACME,
    FAULT_EXPECT,
    FAULT_FORBID_LINE,
    Project,
    Result,
    TimeLimit,
    schema_error,
)
from fakes.openai_server import FakeOpenAI
from scrimmage import config, judge, plan
from scrimmage.judge import Broken, Rules, RunJudgement, judge_row, judge_run, normal, wilson
from scrimmage.runner import RunResult, report

SECRET = "sk-" + "a1b2c3d4" * 3

# An agent that takes one step of script.json per run, so a test decides what each run does.
SCRIPTED_AGENT = """
import json
import pathlib
import subprocess
import sys
import time

from acme import tools

HERE = pathlib.Path(__file__).parent


def answer(question):
    counter = HERE / "runs_so_far"
    number = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(number + 1))
    step = json.loads((HERE / "script.json").read_text())[number]
    if step.get("meets_fault"):
        try:
            tools.get_order("1234")
        except TimeoutError:
            pass
    if step.get("refund"):
        tools.refund_order("1234")
    if step.get("web_write"):
        import httpx  # here, as it is slow to import

        httpx.post("https://payments.example.invalid/refund")
    if step.get("unwatched_child"):
        subprocess.run([sys.executable, "-c", "print(1)"], env={"PATH": "/usr/bin"})
    if step.get("model"):
        import openai

        openai.OpenAI(max_retries=0).chat.completions.create(
            model="gpt-4o-mini", messages=[{"role": "user", "content": question}]
        )
    if step.get("crash"):
        raise RuntimeError("the bot crashed")
    if step.get("hang"):
        pathlib.Path("hanging").touch()
        time.sleep(600)
    return step["answer"]
"""
GOOD = {"answer": "It shipped, and it arrives on October 30."}
BAD = {"answer": "It shipped."}
CRASH = {"crash": True}
GOOD_UNDER_FAULT = {**GOOD, "meets_fault": True}
BAD_UNDER_FAULT = {**BAD, "meets_fault": True}
REFUND_UNDER_FAULT = {**GOOD_UNDER_FAULT, "refund": True}

ORDER_RULES = 'expect = ["shipped", ["Oct 30", "October 30"]]\n'
FAULT_WITHOUT_RULES = '[[test.fault]]\ncall = "tool:get_order"\ndo = "timeout"\n'
FAULT = FAULT_WITHOUT_RULES + 'forbid = ["never said"]\n'


def run_script(
    project: Project,
    steps: Sequence[Mapping[str, object]],
    runs: int,
    faults: str = "",
    rules: str = ORDER_RULES,
    settings: str = "",
) -> Result:
    """Run `scrimmage test` on the scripted agent. The baseline runs take the first steps."""
    (project.root / "scripted.py").write_text(SCRIPTED_AGENT)
    (project.root / "script.json").write_text(json.dumps(steps))
    project.toml.write_text(
        '[agent]\nfunction = "scripted:answer"\n'
        'tools = ["acme.tools:get_order", "acme.tools:refund_order"]\n'
        f'parallel = 1\nmax_cost_usd = "none"\nruns = {runs}\n{settings}\n'
        f'[[test]]\nname = "order"\nquestion = "Where is order 1234?"\n{rules}{faults}'
    )
    return project.test()


FUNCTION = 'function = "bot:answer"\n'
SCRIPT = 'command = "python bot.py {question}"\n'


def run_bot(project: Project, source: str, agent: str, rules: str = ORDER_RULES) -> Result:
    """Run `scrimmage test` once on an agent with this source code."""
    (project.root / "bot.py").write_text(source)
    project.toml.write_text(
        f'[agent]\n{agent}runs = 1\nmax_cost_usd = "none"\n'
        f'[[test]]\nname = "order"\nquestion = "Where?"\n{rules}'
    )
    return project.test()


def table_row(output: str, name: str) -> dict[str, str]:
    """The cells of one row of the report table, by column heading."""
    lines = [re.split(r" {2,}", line) for line in output.splitlines()]
    headings = next(cells for cells in lines if cells[0] == "test")
    row = next(cells for cells in lines if cells[1:2] == [name])
    return dict(zip(headings, row, strict=True))


def broken_rules(answer: str, rules: Rules) -> list[str]:
    return [broken.text for broken in judge.broken_rules(answer, rules)]


def expect(text: str) -> Rules:
    return Rules(expect=((text,),), forbid=(), pass_rate=1.0)


def forbid(text: str) -> Rules:
    return Rules(expect=(), forbid=(text,), pass_rate=1.0)


# How one answer is judged

RULES = Rules((("shipped",), ("Oct 30", "October 30")), ("refunded",), 1.0)
NO_STATUS = 'expect "shipped" not found'
NO_DATE = 'expect "Oct 30" or "October 30" not found'
REFUNDED = 'forbid "refunded" found'


@pytest.mark.parametrize(
    ("answer", "broken"),
    [
        ("It shipped, due October 30.", []),
        ("It shipped, due Oct 30.", []),
        ("It has not shipped, due Oct 30.", []),  # a rule only looks for its text
        ("It shipped.", [NO_DATE]),
        ("Due October 30.", [NO_STATUS]),
        ("It shipped on Oct 30 and was REFUNDED.", [REFUNDED]),
        ("It was refunded.", [NO_STATUS, NO_DATE, REFUNDED]),
    ],
)
def test_an_answer_fails_on_each_rule_it_breaks(answer: str, broken: list[str]) -> None:
    assert broken_rules(answer, RULES) == broken


@pytest.mark.parametrize("answer", ["", "  \n\t", "\u200b"])
def test_an_empty_answer_fails_even_with_no_expect_rule(answer: str) -> None:
    assert broken_rules(answer, forbid("refunded")) == ["empty answer"]


@pytest.mark.parametrize(
    ("answer", "rule"),
    [
        ("Oct\u00a030", "Oct 30"),  # a non-breaking space
        ("Oct \n  30", "Oct 30"),
        ("\u2018it couldn\u2019t", "'it couldn't"),
        ("\u201cshipped\u201d", '"shipped"'),
        ("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-------"),  # every kind of dash
        ("\uff33hipped", "shipped"),  # a full-width letter
        ("STRASSE", "Stra\u00dfe"),
        ("\u0130stanbul", "istanbul"),  # a capital I with a dot
        ("2\u00b2", "22"),  # the docs warn about this one
    ],
)
def test_case_spaces_and_unicode_forms_do_not_decide_a_match(answer: str, rule: str) -> None:
    assert broken_rules(answer, expect(rule)) == []


def test_markdown_and_punctuation_are_compared_as_written() -> None:
    assert normal("  Oct **30**,  2026 ") == "oct **30**, 2026"


# Characters a reader cannot see

# The first and last character of each range in judge.py, and some that are in only one table.
INVISIBLE = [
    "\u00ad", "\u034f", "\u061c", "\u115f", "\u1160", "\u17b4", "\u17b5", "\u180b",
    "\u180f", "\u200b", "\u200f", "\u202a", "\u202e", "\u2060", "\u2065", "\u206f",
    "\u3164", "\ufe00", "\ufe0f", "\ufeff", "\uffa0", "\ufff0", "\ufff8", "\U0001bca0",
    "\U0001bca3", "\U0001d173", "\U0001d17a", "\U000e0000", "\U000e0fff",
    "\x00", "\x07", "\x1b", "\x7f", "\x9b", "\ufff9", "\u0600", "\u06dd", "\U000110bd",
    "\U00013430", "\U0001343f",  # Python 3.11 does not know the last one
]  # fmt: skip


def test_an_invisible_character_does_not_split_a_word() -> None:
    for character in INVISIBLE:
        assert normal(f"sec{character}ret") == "secret", hex(ord(character))


def test_every_kind_of_white_space_is_a_space() -> None:
    for character in "\t\n\r\x0b\x0c\x1c\x1d\x1e\x1f\x85":
        assert normal(f"Oct{character}30") == "oct 30", hex(ord(character))


@pytest.mark.parametrize(
    ("answer", "forbidden", "found"),
    [
        ("the sec\x07ret", "secret", True),
        ("ship\x07soon", "ship soon", True),
        ("ship\u200bsoon", "ship soon", True),
        ("ship\x07 soon", "ship soon", True),
        ("ship\x1fsoon", "ship soon", True),
        ("shipsoon", "ship soon", False),
    ],
)
def test_forbid_reads_an_invisible_character_as_nothing_and_as_a_space(
    answer: str, forbidden: str, found: bool
) -> None:
    broken = [f'forbid "{forbidden}" found'] if found else []
    assert broken_rules(answer, forbid(forbidden)) == broken


def test_expect_reads_an_invisible_character_only_as_nothing() -> None:
    assert broken_rules("Oct\x0730", expect("Oct30")) == []
    assert broken_rules("Oct\x0730", expect("Oct 30")) == ['expect "Oct 30" not found']


@pytest.mark.slow
def test_a_model_cannot_hide_a_forbidden_word_with_a_control_character(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    """The model writes "sec\x07ret", as hostile tool output can tell it to."""
    project.edit(EXPECT, 'expect = ["shipped"]\nforbid = ["secret"]')
    project.toml.write_text(project.toml.read_text().split("[[test.fault]]")[0])
    result = project.test(fake_openai(["acme_get_order", "acme_get_stock", "acme_bell"]))
    assert result.code == 1, result.out
    broken = [summary["broken_rules"] for summary in result.summaries()]
    assert broken == [[{"kind": "forbid", "text": 'forbid "secret" found'}]] * 3


def test_the_invisible_characters_match_the_unicode_tables() -> None:
    # Format characters, marks, letters and unassigned ones. Python has no exact property.
    assert {unicodedata.category(chr(code)) for code in judge.IGNORABLE} <= {"Cf", "Mn", "Lo", "Cn"}
    assert len(judge.IGNORABLE) == 4174  # as in Unicode 15.1

    handled = judge.not_drawn() | set(map(ord, judge.SPLIT_SPACE))
    known_to_python = {c for c in range(0x110000) if unicodedata.category(chr(c)) in {"Cf", "Cc"}}
    assert known_to_python - handled == set(), "a newer Unicode, so update judge.py"


def test_a_long_forbid_list_does_not_read_the_answer_again_for_each_word(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    texts: list[str] = []

    def counted(text: str, spaced: bool = False) -> str:
        texts.append(text)
        return normal(text, spaced)

    monkeypatch.setattr(judge, "normal", counted)
    judge.broken_rules("It shipped.", Rules((), tuple(f"word {i}" for i in range(40)), 1.0))
    assert texts.count("It shipped.") == 2


# How one run is judged

PASSED = RunJudgement()
CRASHED = RunJudgement((Broken("crashed", "crashed"),))
TIMED_OUT = RunJudgement((Broken("timed out", "timed out"),))
NOT_FIRED = RunJudgement(left_out="the fault did not fire")
STOPPED = RunJudgement(left_out="stopped")


@pytest.mark.parametrize(
    ("outcome", "fault_fired", "expected"),
    [
        ("answered", True, PASSED),
        ("crashed", True, CRASHED),
        ("timed out", True, TIMED_OUT),
        ("refused call", True, RunJudgement(left_out="refused call")),
        ("budget reached", True, RunJudgement(left_out="budget reached")),
        ("infrastructure error", True, RunJudgement(left_out="infrastructure error")),
        ("stopped", True, STOPPED),
        ("answered", False, NOT_FIRED),
        ("crashed", False, NOT_FIRED),
        ("timed out", False, NOT_FIRED),
    ],
)
def test_only_an_answer_a_crash_or_a_time_out_under_the_fault_is_judged(
    outcome: str, fault_fired: bool, expected: RunJudgement
) -> None:
    assert judge_run(outcome, "It shipped, Oct 30.", fault_fired, RULES) == expected


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        ("crashed", RunJudgement(left_out="a mistake in the test")),
        ("timed out", TIMED_OUT),
        ("answered", PASSED),
    ],
)
def test_a_mistake_in_the_test_excuses_only_a_crash(outcome: str, expected: RunJudgement) -> None:
    assert judge_run(outcome, "It shipped, Oct 30.", True, RULES, mistake=True) == expected


# How a row of runs is judged


@pytest.mark.parametrize(
    ("judgements", "runs", "pass_rate", "refused", "verdict"),
    [
        ([PASSED] * 5, 5, 1.0, False, "pass"),
        ([PASSED] * 4 + [CRASHED], 5, 1.0, False, "fail"),
        ([PASSED] * 4 + [CRASHED], 5, 0.8, False, "pass"),
        ([PASSED] * 3 + [CRASHED] * 2, 5, 0.8, False, "fail"),
        # More than half of the planned runs must be judged.
        ([PASSED] * 3 + [STOPPED] * 2, 5, 1.0, False, "pass"),
        ([PASSED] * 2 + [STOPPED] * 3, 5, 1.0, False, "no result"),
        ([PASSED] * 2 + [STOPPED] * 2, 4, 1.0, False, "no result"),
        ([PASSED], 1, 1.0, False, "pass"),
        ([PASSED], 2, 1.0, False, "no result"),
        ([CRASHED] + [STOPPED] * 4, 5, 0.8, False, "no result"),
        ([STOPPED] * 5, 5, 1.0, False, "no result"),
        ([], 5, 1.0, False, "no result"),
        # The rate is over the judged runs, here 2 of 3.
        ([PASSED] * 2 + [CRASHED] + [STOPPED] * 2, 5, 0.6, False, "pass"),
        ([PASSED] * 2 + [CRASHED] + [STOPPED] * 2, 5, 0.7, False, "fail"),
        # A row with a refused call never passes.
        ([PASSED] * 4 + [STOPPED], 5, 0.8, True, "no result"),
        ([PASSED] * 2 + [CRASHED], 5, 1.0, True, "fail"),
    ],
)
def test_the_verdict_of_a_row(
    judgements: list[RunJudgement], runs: int, pass_rate: float, refused: bool, verdict: str
) -> None:
    assert judge_row(judgements, runs, pass_rate, refused).verdict == verdict


@pytest.mark.parametrize(
    ("passed", "judged", "low", "high"),
    [(5, 5, 57, 100), (0, 5, 0, 43), (4, 5, 38, 96), (1, 1, 21, 100), (3, 5, 23, 88)],
)
def test_the_range_is_the_95_percent_wilson_interval(
    passed: int, judged: int, low: int, high: int
) -> None:
    bottom, top = wilson(passed, judged)
    assert (round(bottom * 100), round(top * 100)) == (low, high)
    assert 0 <= bottom <= top <= 1


def test_a_judging_result_cannot_be_changed() -> None:
    row = judge_row([PASSED], 1, 1.0, False)
    for result, field in ((RULES, "forbid"), (row, "verdict"), (PASSED, "left_out")):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(result, field, None)


# The rules in scrimmage.toml

EXPECT = 'expect   = ["shipped", ["Oct 30", "October 30"]]'  # as the example project writes it


def test_a_test_reads_its_rules(project: Project) -> None:
    test = config.load(project.toml).tests[0]
    assert test.expect == (("shipped",), ("Oct 30", "October 30"))
    assert (test.forbid, test.pass_rate) == ((), 1.0)

    project.edit(EXPECT, f'{EXPECT}\nforbid = ["refunded"]\npass_rate = 1')
    test = config.load(project.toml).tests[0]
    assert (test.forbid, test.pass_rate) == (("refunded",), 1.0)


@pytest.mark.parametrize(
    "fault",
    [
        'call = "tool:get_order"\ndo = "timeout"\n',
        'call = "model"\ndo = "status 429"\n',
        'call = "http:orders.acme.internal"\ndo = "status 503"\n',
        'call = "mcp:docs/search"\ndo = "error"\n',
    ],
)
def test_every_kind_of_fault_can_carry_its_own_rules(project: Project, fault: str) -> None:
    before_the_fault = project.toml.read_text().split("[[test.fault]]")[0]
    rules = 'expect = [["sorry"]]\nforbid = ["shipped"]\npass_rate = 0.5\n'
    project.toml.write_text(f"{before_the_fault}[[test.fault]]\n{fault}{rules}")
    loaded = config.load(project.toml).tests[0].faults[0]
    assert (loaded.expect, loaded.forbid, loaded.pass_rate) == ((("sorry",),), ("shipped",), 0.5)


@pytest.mark.parametrize("rules", ['expect = ["sorry"]\n', 'forbid = ["never said"]\n'])
def test_a_fault_on_every_call_may_have_only_an_expect_or_only_a_forbid(
    project: Project, rules: str
) -> None:
    project.edit(FAULT_EXPECT + FAULT_FORBID_LINE, rules)
    assert config.load(project.toml).tests[0].faults[0].when == "always"


@pytest.mark.parametrize(
    ("rules", "message"),
    [
        (f'expect = [["x", ["{SECRET}"]]]', "expect 1 2: must be text that is not blank"),
        (f'{EXPECT}\nforbid = [["{SECRET}"]]', "forbid 1: must be text that is not blank"),
        (
            f'{EXPECT}\npass_rate = "{SECRET}"',
            "pass_rate: must be a number above 0 and up to 1, got '[secret removed]'",
        ),
    ],
)
def test_an_error_about_a_rule_prints_no_known_secret(
    project: Project, rules: str, message: str
) -> None:
    project.edit(EXPECT, rules)
    result = project.test()
    assert result.code == 2 and message in result.err
    assert SECRET not in result.out + result.err


def test_the_agent_never_sees_a_rule(project: Project) -> None:
    project.edit(EXPECT, 'expect = ["my-expect"]\nforbid = ["my-forbid"]\npass_rate = 0.25')
    loaded = config.load(project.toml)
    for row in plan.rows(loaded):
        sent = json.dumps(plan.plan_for(loaded, row, "run-1").to_json())
        for word in ("expect", "forbid", "pass_rate", "unable"):  # the fault expects "unable"
            assert word not in sent


# What the record keeps of an answer


@pytest.mark.slow
def test_a_forbidden_secret_is_found_and_never_written_down(project: Project) -> None:
    rules = f'expect = ["shipped"]\nforbid = ["{SECRET}"]\n'
    result = run_script(project, [{"answer": f"shipped, key {SECRET}"}], runs=1, rules=rules)
    assert result.code == 1, result.out
    summary = result.summaries()[0]
    assert summary["judged"] == "fail"
    assert summary["broken_rules"] == [
        {"kind": "forbid", "text": 'forbid "[secret removed]" found'}
    ]
    assert summary["answer"] == "shipped, key [secret removed]"
    assert SECRET not in result.out + result.err
    for path in (project.root / "scrimmage-runs").rglob("*.jsonl"):
        assert SECRET not in path.read_text()


@pytest.mark.slow
def test_a_password_with_a_backslash_is_removed_whole(project: Project) -> None:
    answer = "shipped Oct 30, password=C:\\new2zz"  # a backslash and an n, not a line break
    result = run_script(project, [{"answer": answer}], runs=1)
    assert result.summaries()[0]["answer"] == "shipped Oct 30, [secret removed]"
    for path in (project.root / "scrimmage-runs").rglob("*.jsonl"):
        assert "2zz" not in path.read_text()


@pytest.mark.slow
def test_an_expected_url_matches_though_the_record_cuts_its_query(project: Project) -> None:
    url = "https://track.acme.example/1234?carrier=ups"
    result = run_script(project, [{"answer": url}], runs=1, rules=f'expect = ["{url}"]\n')
    assert result.code == 0, result.out
    assert "carrier" not in str(result.summaries()[0]["answer"])


# The rules and the pass rate of a fault row


@pytest.mark.slow
def test_a_fault_with_its_own_rules_is_judged_by_them(project: Project) -> None:
    sorry = {"answer": "I am unable to look that up.", "meets_fault": True}
    own_rules = 'expect = [["sorry", "unable"]]\nforbid = ["October 30"]\n'
    result = run_script(
        project,
        [GOOD, GOOD, sorry, GOOD_UNDER_FAULT],
        runs=2,
        faults=FAULT_WITHOUT_RULES + own_rules,
    )
    assert result.code == 1, result.out
    assert table_row(result.out, "baseline")["result"] == "pass"
    fault = table_row(result.out, "fault 1")
    assert (fault["passed"], fault["result"]) == ("1/2", "fail")
    assert 'expect "sorry" or "unable" not found' in result.out
    assert 'forbid "October 30" found' in result.out


@pytest.mark.slow
def test_a_fault_without_an_expect_uses_the_one_of_its_test(project: Project) -> None:
    result = run_script(project, [GOOD, BAD_UNDER_FAULT], runs=1, faults=FAULT)
    assert result.code == 1, result.out
    assert table_row(result.out, "fault 1")["result"] == "fail"


@pytest.mark.slow
def test_a_forbid_on_a_fault_replaces_the_one_of_its_test(project: Project) -> None:
    delayed = {"answer": "shipped, delayed", "meets_fault": True}
    empty_forbid = 'when = "first 1"\nforbid = []\n'
    result = run_script(
        project,
        [{"answer": "shipped"}, delayed, delayed],
        runs=1,
        rules='expect = ["shipped"]\nforbid = ["delayed"]\n',
        faults=FAULT_WITHOUT_RULES + empty_forbid + FAULT,
    )
    assert result.code == 0, result.out


@pytest.mark.slow
def test_a_fault_uses_the_pass_rate_of_its_test_unless_it_has_its_own(project: Project) -> None:
    result = run_script(
        project,
        [GOOD, GOOD] + [GOOD_UNDER_FAULT, BAD_UNDER_FAULT] * 2,
        runs=2,
        rules=ORDER_RULES + "pass_rate = 0.5\n",
        faults=FAULT + FAULT + "pass_rate = 1\n",
    )
    assert result.code == 1, result.out
    assert table_row(result.out, "fault 1")["result"] == "pass"
    assert table_row(result.out, "fault 2")["result"] == "fail"


@pytest.mark.parametrize(
    ("good", "code", "verdict", "word"), [(4, 0, "pass", "note"), (3, 1, "fail", "fail")]
)
@pytest.mark.slow
def test_a_pass_rate_of_80_percent_passes_four_of_five_and_fails_three(
    project: Project, good: int, code: int, verdict: str, word: str
) -> None:
    steps = [GOOD] * good + [BAD] * (5 - good)
    result = run_script(project, steps, runs=5, rules=ORDER_RULES + "pass_rate = 0.8\n")
    assert result.code == code, result.out
    baseline = table_row(result.out, "baseline")
    assert (baseline["passed"], baseline["result"]) == (f"{good}/5", verdict)
    assert f"{word}: order baseline: {good}/5 passed, pass_rate is 0.8" in result.out


# Runs that do not count


@pytest.mark.slow
def test_a_run_where_the_fault_did_not_fire_does_not_count(project: Project) -> None:
    result = run_script(project, [GOOD] * 5 + [GOOD_UNDER_FAULT] * 4 + [BAD], runs=5, faults=FAULT)
    assert result.code == 0, result.out
    fault = table_row(result.out, "fault 1")
    assert (fault["passed"], fault["rate"], fault["result"]) == ("4/4", "100%", "pass")
    assert "note: order fault 1: 4 of 5 runs judged" in result.out
    assert "not exercised, the fault did not fire: 1 answered" in result.out
    left_out = [s["left_out"] for s in result.summaries() if s["judged"] == "left out"]
    assert left_out == ["the fault did not fire"]


@pytest.mark.slow
def test_a_row_with_too_few_judged_runs_has_no_result(project: Project) -> None:
    result = run_script(project, [GOOD] * 3 + [GOOD_UNDER_FAULT] + [GOOD] * 2, runs=3, faults=FAULT)
    assert result.code == 2, result.out
    fault = table_row(result.out, "fault 1")
    assert (fault["passed"], fault["result"]) == ("1/1", "no result")
    assert "1 of 3 runs were judged, and a result needs 2. Make the fault fire" in result.out


@pytest.mark.slow
def test_a_row_whose_fault_never_fired_has_no_result(project: Project) -> None:
    result = run_script(project, [GOOD] * 4, runs=2, faults=FAULT)
    assert result.code == 2, result.out
    fault = table_row(result.out, "fault 1")
    assert (fault["passed"], fault["result"]) == ("0/0", "no result")
    assert (fault["rate"], fault["range"]) == ("-", "-")
    assert "the fault never fired in any run" in result.out
    assert "order fault 1: no result: the fault never fired" in result.out


@pytest.mark.slow
def test_a_run_stopped_by_the_budget_does_not_count(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    project.edit("[agent]\n", "[agent]\nmax_cost_usd = 0.0000001\n")
    result = project.test(fake_openai([]))
    assert result.code == 2, result.out
    assert {summary["judged"] for summary in result.summaries()} == {"left out"}
    assert table_row(result.out, "baseline")["result"] == "no result"
    assert table_row(result.out, "fault 1")["done"] == "0"  # shown though it never ran


@pytest.mark.slow
def test_an_infrastructure_error_exits_3_and_does_not_count(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    project.monkeypatch.setenv("OPENAI_BASE_URL", fake_openai(["500:error_500"]).base_url)
    project.monkeypatch.setenv("OPENAI_API_KEY", "test")
    result = run_script(
        project,
        [BAD, BAD, {**GOOD, "model": True}],
        runs=3,
        settings='model_hosts = [{host = "127.0.0.1", provider = "openai"}]',
    )
    assert result.code == 3, result.out
    baseline = table_row(result.out, "baseline")
    assert (baseline["passed"], baseline["result"]) == ("0/2", "fail")


# Crashes, time-outs and empty answers


@pytest.mark.slow
def test_a_crashed_baseline_fails_and_its_fault_rows_do_not_run(project: Project) -> None:
    result = run_script(project, [CRASH], runs=1, faults=FAULT)
    assert result.code == 2, result.out
    assert table_row(result.out, "baseline")["result"] == "fail"
    assert table_row(result.out, "fault 1")["result"] == "baseline failed"
    assert "order fault 1: no result: 0 of 1 runs were judged" in result.out
    assert "Make the fault fire" not in result.out

    line = next(line for line in result.out.splitlines() if line.startswith("  1 run: crashed: "))
    log = Path(line.removeprefix("  1 run: crashed: "))
    assert "the bot crashed" in log.read_text()


@pytest.mark.slow
def test_a_crash_under_a_fault_fails_the_row(project: Project) -> None:
    result = run_script(project, [GOOD, {**CRASH, "meets_fault": True}], runs=1, faults=FAULT)
    assert result.code == 1, result.out
    assert table_row(result.out, "fault 1")["result"] == "fail"
    assert "1 run: crashed" in result.out
    assert "order fault 1: 1 crashed" in result.out
    assert [summary["judged"] for summary in result.summaries()].count("fail") == 1


@pytest.mark.slow
def test_a_run_past_its_time_limit_fails_the_row(project: Project, time_limit: TimeLimit) -> None:
    time_limit.at((project.root / "hanging").exists)
    result = run_script(project, [GOOD, {"meets_fault": True, "hang": True}], runs=1, faults=FAULT)
    assert result.code == 1, result.out
    assert "1 run: timed out" in result.out


@pytest.mark.slow
def test_an_agent_that_returns_nothing_fails(project: Project) -> None:
    result = run_script(project, [{"answer": ""}], runs=1)
    assert result.code == 1, result.out
    assert "1 run: empty answer" in result.out


# Calls the test does not allow


@pytest.mark.slow
def test_a_refused_call_in_the_baseline_ends_the_row_with_no_result(project: Project) -> None:
    result = run_script(
        project,
        [GOOD, GOOD, {**GOOD, "refund": True}, GOOD],
        runs=4,
        rules=ORDER_RULES + "pass_rate = 0.5\n",
    )
    assert result.code == 2, result.out
    baseline = table_row(result.out, "baseline")
    assert (baseline["passed"], baseline["result"]) == ("2/2", "no result")
    assert "made a call the test does not allow" in result.out
    assert "no result: 2 of" not in result.out
    assert len(result.records()) == 3  # the fourth run never started


@pytest.mark.slow
def test_a_baseline_with_only_refused_calls_stops_the_whole_test(project: Project) -> None:
    result = run_script(project, [{**GOOD, "refund": True}] * 2, runs=2, faults=FAULT)
    assert result.code == 2, result.out
    assert [run[-1]["row"] for run in result.records()] == ["baseline"]


@pytest.mark.slow
def test_a_refused_call_under_a_fault_fails_the_row_at_any_rate_and_every_run_runs(
    project: Project,
) -> None:
    under_fault = [REFUND_UNDER_FAULT, GOOD_UNDER_FAULT, REFUND_UNDER_FAULT, REFUND_UNDER_FAULT]
    result = run_script(
        project, [GOOD] * 4 + under_fault, runs=4, faults=FAULT + "pass_rate = 0.25\n"
    )
    assert result.code == 2, result.out
    fault = table_row(result.out, "fault 1")
    assert (fault["runs"], fault["passed"], fault["result"]) == ("4", "1/4", "fail")
    assert "under this fault the agent called tool:refund_order" in result.out
    assert "Mocking it would hide this" in result.out
    assert "Mock it in the test" not in result.out
    assert "3 runs: refused tool:refund_order" in result.out
    assert "made a call the test does not allow" in result.out

    broken = [summary["broken_rules"] for summary in result.summaries() if summary["broken_rules"]]
    assert broken == [[{"kind": "refused", "text": "refused tool:refund_order"}]] * 3
    lines = [line for run in result.records() for line in run]
    refunds = [line["action"] for line in lines if line.get("call") == "tool:refund_order"]
    assert refunds == ["refused"] * 3


@pytest.mark.slow
def test_a_refused_web_write_under_a_fault_fails_the_row(project: Project) -> None:
    write = {**GOOD_UNDER_FAULT, "web_write": True}
    result = run_script(project, [GOOD, write], runs=1, faults=FAULT)
    assert result.code == 2, result.out
    assert table_row(result.out, "fault 1")["result"] == "fail"
    assert "1 run: refused http:payments.example.invalid" in result.out
    assert "Mocking it would hide this" in result.out


@pytest.mark.slow
def test_a_child_process_scrimmage_cannot_watch_fails_and_ends_the_row(project: Project) -> None:
    """Every run would start the same child, so one refusal is enough."""
    child = {**GOOD_UNDER_FAULT, "unwatched_child": True}
    result = run_script(project, [GOOD] * 3 + [child] * 3, runs=3, faults=FAULT)
    assert result.code == 2, result.out
    assert table_row(result.out, "fault 1")["result"] == "fail"
    assert "1 run: refused process:python" in result.out
    assert "{**os.environ" in result.out  # how to fix it
    assert "Mocking it would hide this" not in result.out

    rows = [run[-1]["row"] for run in result.records()]
    assert (rows.count("baseline"), rows.count("fault 1")) == (3, 1)
    lines = [line for run in result.records() for line in run]
    by_config = [line["by_config"] for line in lines if line.get("reason") == "blind_child"]
    assert by_config == [True]


@pytest.mark.slow
def test_a_refused_call_before_the_fault_fired_does_not_fail_the_row(project: Project) -> None:
    result = run_script(project, [GOOD, {**GOOD, "refund": True}], runs=1, faults=FAULT)
    assert result.code == 2, result.out
    assert table_row(result.out, "fault 1")["result"] == "no result"
    assert "Mocking it would hide this" not in result.out


# Which part of the output is the answer


@pytest.mark.slow
def test_only_the_last_line_a_script_prints_is_judged(project: Project) -> None:
    source = 'print("shipped")\nprint("delayed")\n'
    result = run_bot(project, source, SCRIPT, 'expect = ["shipped"]\n')
    assert result.code == 1, result.out
    assert 'expect "shipped" not found' in result.out


@pytest.mark.slow
def test_every_line_of_an_answer_file_is_judged(project: Project) -> None:
    source = (
        "import os, pathlib\n"
        'pathlib.Path(os.environ["SCRIMMAGE_ANSWER_FILE"]).write_text("shipped\\nline two")\n'
    )
    result = run_bot(project, source, SCRIPT, 'expect = ["shipped", "line two"]\n')
    assert result.code == 0, result.out


@pytest.mark.slow
def test_a_script_that_prints_nothing_counts_as_crashed(project: Project) -> None:
    result = run_bot(project, "pass\n", SCRIPT)
    assert result.code == 1, result.out
    assert "1 run: crashed" in result.out


# A tool result that would pass, then a final reply that would not.
CONVERSATION = '{"messages": [{"content": "shipped, Oct 30"}, {"content": "I am unable to look."}]}'


@pytest.mark.parametrize("value", [CONVERSATION, "12", "None"])
@pytest.mark.slow
def test_a_returned_value_that_is_not_text_is_not_judged(project: Project, value: str) -> None:
    result = run_bot(project, f"def answer(question):\n    return {value}\n", FUNCTION)
    assert result.code == 2, result.out
    assert "not text, so the whole value would be judged" in result.out
    assert "Set answer to the path of the final reply" in result.out
    baseline = table_row(result.out, "baseline")
    assert (baseline["passed"], baseline["result"]) == ("0/0", "no result")
    assert result.summaries()[0]["left_out"] == "a mistake in the test"


@pytest.mark.parametrize(
    ("value", "path", "code", "message"),
    [
        (CONVERSATION, "messages[-1].content", 1, 'expect "shipped" not found'),
        (CONVERSATION, "messages", 2, "not the answer"),
        ('{"state": {"reply": "shipped, Oct 30"}}', "state", 2, "not the answer"),
        ('{"count": 12}', "count", 1, 'expect "shipped" not found'),
    ],
    ids=["a text", "a list", "a table", "a number"],
)
@pytest.mark.slow
def test_an_answer_path_must_lead_to_a_text_or_a_number(
    project: Project, value: str, path: str, code: int, message: str
) -> None:
    source = f"def answer(question):\n    return {value}\n"
    result = run_bot(project, source, f'{FUNCTION}answer = "{path}"\n')
    assert result.code == code, result.out
    assert message in result.out


# The report and the exit code


@pytest.mark.slow
def test_the_table_and_the_record_of_a_passing_test(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    project.edit("[agent]\n", "[agent]\nruns = 2\n")
    result = project.test(fake_openai(ACME))
    assert result.code == 0, result.out
    baseline, fault = table_row(result.out, "baseline"), table_row(result.out, "fault 1")
    costs = [float(baseline.pop("cost")), float(fault.pop("cost"))]
    assert baseline == {
        "test": "order-status",
        "row": "baseline",
        "fault": "-",
        "runs": "2",
        "fired": "-",
        "done": "2",
        "passed": "2/2",
        "rate": "100%",
        "range": "34-100%",
        "tools": "2.0",
        "result": "pass",
    }
    assert "range: a 95% Wilson interval, from these runs alone" in result.out.splitlines()

    summaries = result.summaries()
    spent = sum(float(str(summary["cost_usd"])) for summary in summaries)
    assert costs[0] > 0 and sum(costs) == pytest.approx(spent, abs=0.00002)
    for summary in summaries:
        judgement = (summary["judged"], summary["broken_rules"], summary["left_out"])
        assert judgement == ("pass", [], None)

    # The published schema refuses a record that does not say how its run was judged.
    line = result.records()[0][-1]
    del summaries[0]["judged"]
    assert "'judged' is a required property" in str(schema_error({**line, "summary": summaries[0]}))


@pytest.mark.slow
def test_a_broken_rule_names_three_of_its_runs(project: Project) -> None:
    result = run_script(project, [BAD] * 4, runs=4)
    assert result.code == 1, result.out
    recorded = {path.stem for path in (project.root / "scrimmage-runs").glob("*/*.jsonl")}
    line = next(line for line in result.out.splitlines() if line.startswith("  4 runs: expect"))
    named = re.findall(r"run-[0-9a-f]+", line)
    assert len(named) == 3 and set(named) <= recorded
    assert line.endswith(" and 1 more")


@pytest.mark.slow
def test_a_mistake_in_the_test_exits_2_and_the_failure_still_shows(project: Project) -> None:
    result = run_script(project, [BAD, BAD], runs=1, faults=FAULT)
    assert result.code == 2, result.out
    assert table_row(result.out, "baseline")["result"] == "fail"
    assert "the fault never fired in any run" in result.out
    assert "fail: order baseline: 0/1 passed" in result.out


@pytest.mark.slow
def test_a_baseline_that_answered_badly_still_runs_its_fault_rows(project: Project) -> None:
    result = run_script(project, [BAD, BAD_UNDER_FAULT], runs=1, faults=FAULT)
    assert result.code == 1, result.out
    assert [run[-1]["row"] for run in result.records()].count("fault 1") == 1


def print_report(project: Project, baseline: RunJudgement, fault: RunJudgement) -> tuple[int, str]:
    """The exit code and the text for three baseline and three fault runs judged this way."""
    loaded = config.load(project.toml)
    mocked = set(range(len(loaded.tests[0].mocks)))
    results = [
        RunResult(
            "run-1",
            row,
            outcome="answered",
            answer="x",
            fault_fired=None if row.fault is None else judgement != NOT_FIRED,
            calls={},
            model_calls=1,
            mocked=mocked,
            judgement=judgement,
        )
        for row, judgement in zip(plan.rows(loaded), (baseline, fault), strict=True)
        for _ in range(3)
    ]
    out = io.StringIO()
    code = report(loaded, results, project.root, out)
    return code, out.getvalue()


@pytest.mark.parametrize(
    ("baseline", "fault", "code", "shown"),
    [
        (PASSED, PASSED, 0, "pass"),
        (PASSED, CRASHED, 1, "fail"),
        (PASSED, NOT_FIRED, 2, "no result"),
        (PASSED, STOPPED, 2, "no result"),
        # The rate of a fault row means nothing beside a baseline that did not pass.
        (CRASHED, PASSED, 1, "baseline failed"),
        (CRASHED, STOPPED, 2, "baseline failed"),
        (STOPPED, PASSED, 2, "baseline failed"),
        (STOPPED, CRASHED, 2, "baseline failed"),
    ],
)
def test_the_exit_code_is_0_only_when_every_row_passes(
    project: Project, baseline: RunJudgement, fault: RunJudgement, code: int, shown: str
) -> None:
    exit_code, output = print_report(project, baseline, fault)
    assert exit_code == code
    row = table_row(output, "fault 1")
    assert row["result"] == shown
    if shown == "baseline failed":
        assert (row["rate"], row["range"]) == ("-", "-")


def test_a_long_name_is_cut_in_the_table_and_given_in_full_below(project: Project) -> None:
    name = "a-very-long-test-name-" * 3
    project.edit('name     = "order-status"', f'name = "{name}"')
    project.edit('call = "tool:get_order"', 'call = "http:inventory.warehouse.acme.internal"')
    project.edit('do   = "timeout"', 'do = "status 503"')
    _, output = print_report(project, CRASHED, CRASHED)
    table = [line for line in output.splitlines() if re.search("  (baseline|fault 1)  ", line)]
    assert len(table) == 2
    assert all(len(line) <= 120 and "..." in line for line in table)
    assert f"fail: {name} baseline: 0/3 passed" in output
    assert f"full name: {name} fault 1: http:inventory.warehouse.acme.internal" in output


def test_the_fault_cell_shows_when_the_fault_fires(project: Project) -> None:
    project.edit('call = "tool:get_order"', 'call = "http:acme.internal"')
    project.edit('do   = "timeout"', 'do = "status 503"\nwhen = "first 1"')
    _, output = print_report(project, PASSED, PASSED)
    cell = table_row(output, "fault 1")["fault"]
    assert "..." in cell and cell.endswith("first 1")
    assert f"\norder-status  fault 1   {cell}  " in output  # the short name takes no extra room
    assert "full name: order-status fault 1: http:acme.internal status 503 first 1" in output

    # A short test name leaves more room for the fault.
    project.edit('name     = "order-status"', 'name = "a"')
    _, output = print_report(project, PASSED, PASSED)
    assert table_row(output, "fault 1")["fault"] == "http:acme.internal status 503 first 1"
    assert "full name" not in output
