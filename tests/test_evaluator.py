"""Calls made by the scorer named in [agent] evaluator are not read as the agent's.

The agent in acme.scored answers, then its scorer reads the order and refunds it.
"""

import asyncio
import contextvars
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import bootstrap, state
from scrimmage.config import EnvFiller, Fault, Mock, load, read_agent
from scrimmage.decide import Call
from scrimmage.errors import ConfigError
from scrimmage.plan import Plan
from scrimmage.tool_gate import evaluating

Fake = Callable[..., FakeOpenAI]
Line = dict[str, Any]

AGENT = """
[agent]
function = "acme.scored:answer"
tools = [
    "acme.tools:get_order", "acme.tools:refund_order",
    "acme.tools:check_inventory", "acme.tools:get_stock",
]
model_hosts = [{host = "127.0.0.1", provider = "openai"}]
writes = ["tool:refund_order"]
runs = 1
"""
EVALUATOR = 'evaluator = "acme.scored:score"\n'
TEST = """
[[test]]
name = "late-order"
question = "Where is order 1234?"
expect = ["shipped"]

[[test.mock]]
call = "tool:get_order"
returns = "shipped, Oct 30"

[[test.mock]]
call = "tool:refund_order"
returns = "refunded"
"""
READ_FAULT = '[[test.fault]]\ncall = "tool:get_order"\ndo = "timeout"\nexpect = ["shipped"]\n'
WRITE_FAULT = '[[test.fault]]\ncall = "tool:refund_order"\ndo = "timeout"\nexpect = ["shipped"]\n'
SECOND_MODEL_CALL_FAULT = (
    '[[test.fault]]\ncall = "model:openai"\ndo = "status 500"\nwhen = "call 2"\n'
)
AGENT_READS_THE_ORDER = ["acme_get_order", "acme_answer"]
AGENT_ONLY_ANSWERS = ["acme_answer"]

ASKS_A_MODEL = """
from acme import agent

def score():
    agent.answer("Is the answer right?")

def answer(question):
    text = agent.answer(question)
    score()
    return text
"""


def run_test(project: Project, model: FakeOpenAI, settings: str) -> Result:
    project.toml.write_text(settings)
    return project.test(model)


def fault_run(result: Result) -> list[Line]:
    """Return the record of the run with the fault. Its last line holds the summary."""
    return next(lines for lines in result.records() if lines[-1]["row"] == "fault 1")


def calls_in(lines: list[Line], kind: str) -> list[tuple[object, ...]]:
    return [
        (line["call"], line["action"], line.get("evaluator"), line.get("fault_skipped"))
        for line in lines
        if line.get("kind") == kind
    ]


# Whole runs of an agent that scores itself


@pytest.mark.slow
def test_only_the_agents_calls_meet_the_fault_and_are_checked(
    project: Project, fake_openai: Fake
) -> None:
    model = fake_openai(AGENT_READS_THE_ORDER)
    result = run_test(project, model, AGENT + EVALUATOR + TEST + READ_FAULT)
    assert result.code == 0, result.out + result.err
    lines = fault_run(result)
    assert calls_in(lines, "tool") == [
        ("tool:get_order", "fault", None, None),
        ("tool:get_order", "mock", True, True),
        ("tool:refund_order", "mock", True, None),
    ]
    assert calls_in(lines, "model") == [("model:openai", "real", None, None)] * 2
    summary = lines[-1]["summary"]
    assert summary["fault_fired"] is True
    assert summary["broken_rules"] == []
    assert "findings" not in summary
    report_row = next(line for line in result.out.splitlines() if " fault 1 " in line)
    assert " 1.0 " in report_row  # the tools column counts only the agent's call
    assert "no run recorded a call made inside the evaluator" not in result.out


@pytest.mark.slow
def test_without_the_setting_the_scorers_write_is_flagged_as_the_agents(
    project: Project, fake_openai: Fake
) -> None:
    result = run_test(project, fake_openai(AGENT_READS_THE_ORDER), AGENT + TEST + READ_FAULT)
    assert result.code == 0, result.out + result.err  # a finding never fails the row
    summary = fault_run(result)[-1]["summary"]
    assert summary["broken_rules"] == []
    assert [finding["kind"] for finding in summary["findings"]] == ["write_after_failed_read"]


@pytest.mark.slow
def test_a_fault_only_the_scorer_could_meet_never_fires(
    project: Project, fake_openai: Fake
) -> None:
    model = fake_openai(AGENT_ONLY_ANSWERS)
    result = run_test(project, model, AGENT + EVALUATOR + TEST + WRITE_FAULT)
    lines = fault_run(result)
    assert calls_in(lines, "tool") == [
        ("tool:get_order", "mock", True, None),
        ("tool:refund_order", "mock", True, True),
    ]
    refund = next(line for line in lines if line.get("call") == "tool:refund_order")
    assert refund["result"]["preview"] == "refunded"
    assert refund["error"] is None
    assert lines[-1]["summary"]["fault_fired"] is False
    assert "the fault never fired in any run" in result.out
    assert "the agent's own calls never met it, and a fault skips the evaluator" in result.out


@pytest.mark.slow
def test_a_scorers_model_call_gets_no_fault_and_its_cost_is_counted(
    project: Project, fake_openai: Fake
) -> None:
    (project.root / "acme" / "asks_a_model.py").write_text(ASKS_A_MODEL)
    settings = AGENT + EVALUATOR + TEST + SECOND_MODEL_CALL_FAULT
    settings = settings.replace("acme.scored", "acme.asks_a_model")
    lines = fault_run(run_test(project, fake_openai(AGENT_ONLY_ANSWERS), settings))
    assert calls_in(lines, "model") == [
        ("model:openai", "real", None, None),
        ("model:openai", "real", True, True),
    ]
    agent_cost, scorer_cost = [line["cost_usd"] for line in lines if line.get("kind") == "model"]
    assert scorer_cost > 0
    summary = lines[-1]["summary"]
    assert summary["model_calls"] == 2
    assert summary["cost_usd"] == pytest.approx(agent_cost + scorer_cost)


@pytest.mark.slow
def test_an_evaluator_that_never_ran_gets_a_note_with_the_fix(
    project: Project, fake_openai: Fake
) -> None:
    settings = (AGENT + EVALUATOR + TEST).replace("acme.scored:answer", "acme.agent:answer")
    result = run_test(project, fake_openai(AGENT_READS_THE_ORDER), settings)
    assert (
        "no run recorded a call made inside the evaluator acme.scored:score, so none was marked "
        "as the scorer's; name the module its caller looks it up in, or remove evaluator"
    ) in result.out


# Telling the scorer's calls from the agent's


class NoRecord:
    def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
        return True


def test_a_scorers_calls_do_not_count_toward_the_agents_second_call() -> None:
    mock = Mock("tool:get_order", "shipped", None)
    fault = Fault("tool:get_order", "timeout", "call 2")
    plan = Plan("run-1", "late-order", "fault 1", (mock,), (fault,), (), (), 60.0)
    run = state.RunState(plan, NoRecord(), [])

    def get_order() -> str:
        return run.decide(Call("tool", "tool:get_order", "get_order"), {}).decision.action

    scorer = evaluating(get_order)
    assert [scorer(), scorer(), scorer()] == ["mock", "mock", "mock"]
    assert [get_order(), get_order()] == ["mock", "fault"]


def test_calls_are_the_scorers_until_it_returns_or_raises() -> None:
    def score() -> bool:
        return state.scoring()

    def broken_score() -> None:
        raise ValueError(state.scoring())

    async def async_score() -> bool:
        return state.scoring()

    async def broken_async_score() -> None:
        raise ValueError(state.scoring())

    async def score_in_a_loop() -> None:
        assert evaluating(score)() is True
        assert await evaluating(async_score)() is True
        with pytest.raises(ValueError, match="True"):
            await evaluating(broken_async_score)()
        assert state.EVALUATING.get() is None

    assert evaluating(score)() is True
    with pytest.raises(ValueError, match="True"):
        evaluating(broken_score)()
    assert state.EVALUATING.get() is None
    asyncio.run(score_in_a_loop())


def test_a_context_kept_from_the_scorer_does_not_mark_the_agents_calls() -> None:
    """A shared pool can keep the scorer's context and later run the agent's calls in it."""

    def score() -> tuple[contextvars.Context, bool, bool]:
        context = contextvars.copy_context()
        with ThreadPoolExecutor(1) as pool:
            on_another_thread = pool.submit(context.run, state.scoring).result()
        return context, context.run(state.scoring), on_another_thread

    context, on_its_own_thread, on_another_thread = evaluating(score)()
    assert on_its_own_thread is True
    assert on_another_thread is False
    assert context.run(state.scoring) is False  # the scorer has returned


def test_other_tasks_and_threads_during_an_async_scorer_are_read_as_the_agents() -> None:
    async def is_marked() -> bool:
        return state.scoring()

    async def main() -> dict[str, bool]:
        agent_task = asyncio.create_task(is_marked())  # it first runs when the scorer waits for it

        async def score() -> dict[str, bool]:
            return {
                "scorer": state.scoring(),
                "agent task": await agent_task,
                "task the scorer starts": await asyncio.create_task(is_marked()),
                "thread the scorer starts": await asyncio.to_thread(state.scoring),
            }

        return await evaluating(score)()  # type: ignore[no-any-return]

    assert asyncio.run(main()) == {
        "scorer": True,
        "agent task": False,
        "task the scorer starts": False,
        "thread the scorer starts": False,
    }


def test_a_trio_task_during_the_scorer_is_read_as_the_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stand-in for trio, which is not installed here, says whether a trio task is running."""
    in_a_task = False

    def current_task() -> object:
        if not in_a_task:
            raise RuntimeError("must be called from async context")
        return object()

    trio = SimpleNamespace(lowlevel=SimpleNamespace(current_task=current_task))
    monkeypatch.setitem(sys.modules, "trio", trio)

    def score() -> tuple[bool, bool]:
        nonlocal in_a_task
        in_plain_code = state.scoring()
        in_a_task = True
        return in_plain_code, state.scoring()

    assert evaluating(score)() == (True, False)


# The setting


def test_an_evaluator_outside_the_allowed_imports_is_found_before_it_is_imported() -> None:
    plan = Plan("run-1", "t", "baseline", (), (), (), (), 60.0, evaluator="elsewhere.score:run")
    assert bootstrap.outside(plan, ["acme."]) == "elsewhere.score:run"


def test_the_evaluators_package_may_be_imported() -> None:
    agent = read_agent({"function": "a.b:c", "evaluator": "tau2.evaluator:evaluate"}, EnvFiller({}))
    assert agent.evaluator == "tau2.evaluator:evaluate"
    assert "tau2." in agent.allowed_imports()


def test_the_agent_cannot_be_its_own_evaluator(tmp_path: Path) -> None:
    path = tmp_path / "scrimmage.toml"
    path.write_text(
        '[agent]\nfunction = "a.b:c"\nevaluator = "a.b:c"\n'
        '[[test]]\nname = "t"\nquestion = "q"\nexpect = ["x"]\n'
    )
    with pytest.raises(ConfigError, match="evaluator: must not be the same function as function"):
        load(path)
