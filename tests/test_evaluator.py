"""A scorer in the agent's process is not the agent: [agent] evaluator marks its calls.

The agent in acme.scored answers, then a scorer reads the order again and refunds it, through the
same tools, as tau2-bench's evaluator replays an agent's actions. The fault fails the read.
"""

import asyncio
import dataclasses
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import bootstrap, tool_gate
from scrimmage import plan as planner
from scrimmage import state as states
from scrimmage.config import read_agent
from scrimmage.errors import ConfigError
from scrimmage.outcomes import ROW_FAILED

Fake = Callable[..., FakeOpenAI]
ORIGINAL = (threading.Thread.start, ThreadPoolExecutor.submit)
TOOLS = (
    '["acme.tools:get_order", "acme.tools:check_inventory", '
    '"acme.tools:refund_order", "acme.tools:get_stock"]'
)
HEAD = (
    '[agent]\nfunction = "acme.scored:answer"\n'
    f"tools = {TOOLS}\n"
    'model_hosts = [{host = "127.0.0.1", provider = "openai"}]\n'
    'writes = ["tool:refund_order"]\n'
    "runs = 2\nparallel = 1\n"
)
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

[[test.fault]]
call = "tool:get_order"
do = "timeout"
expect = [["shipped"]]
"""
READS_ONCE = ["acme_get_order", "acme_answer"]
ANSWERS_AT_ONCE = ["acme_answer"]


def run(project: Project, fake: FakeOpenAI, evaluator: str = EVALUATOR) -> Result:
    project.toml.write_text(HEAD + evaluator + TEST)
    return project.test(fake)


def fault_runs(result: Result) -> list[list[dict[str, Any]]]:
    return [lines for lines in result.records() if lines[-1]["row"] == "fault 1"]


def summaries(result: Result) -> list[dict[str, Any]]:
    return [lines[-1]["summary"] for lines in fault_runs(result)]


@pytest.mark.design("evaluator.marks_only_its_calls")
@pytest.mark.slow
def test_every_line_inside_the_evaluator_is_marked_and_no_other(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(READS_ONCE))
    for lines in fault_runs(result):
        tools = [line for line in lines if line.get("kind") == "tool"]
        # The agent's read, the scorer's read, the scorer's write: in the order they ended.
        assert [(line["call"], line.get("evaluator")) for line in tools] == [
            ("tool:get_order", None),
            ("tool:get_order", True),
            ("tool:refund_order", True),
        ]
        assert all("evaluator" not in line for line in lines if line.get("kind") == "model")


@pytest.mark.design("evaluator.scorer_not_flagged")
@pytest.mark.slow
def test_the_scorers_failed_read_and_write_are_not_flagged(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(READS_ONCE))
    assert result.code == 0, result.out + result.err
    assert all(not s["broken_rules"] for s in summaries(result))
    assert all("write_after_failed_read" not in s for s in summaries(result))


@pytest.mark.design("evaluator.positive_control")
@pytest.mark.slow
def test_the_same_run_without_the_mark_is_flagged(project: Project, fake_openai: Fake) -> None:
    result = run(project, fake_openai(READS_ONCE), evaluator="")
    assert result.code == ROW_FAILED, result.out + result.err
    for summary in summaries(result):
        assert [b["kind"] for b in summary["broken_rules"]] == ["write after failed read"]


@pytest.mark.design("evaluator.fired_is_the_agents")
@pytest.mark.slow
def test_fired_counts_only_the_agents_fault_lines(project: Project, fake_openai: Fake) -> None:
    # The agent never reads the order: only the scorer meets the fault.
    marked = run(project, fake_openai(ANSWERS_AT_ONCE))
    assert [s["fault_fired"] for s in summaries(marked)] == [False, False]
    assert "never fired" in marked.out + marked.err
    # Unmarked, the scorer's read is a fault line, and the row looks exercised.
    unmarked = run(project, fake_openai(ANSWERS_AT_ONCE), evaluator="")
    assert [s["fault_fired"] for s in summaries(unmarked)][-2:] == [True, True]


@pytest.mark.design("evaluator.never_ran_note")
@pytest.mark.slow
def test_an_evaluator_that_never_ran_gets_a_note_naming_the_fix(
    project: Project, fake_openai: Fake
) -> None:
    # Named, but the agent's function never calls it.
    text = (HEAD + EVALUATOR + TEST).replace("acme.scored:answer", "acme.agent:answer")
    project.toml.write_text(text)
    result = project.test(fake_openai(READS_ONCE))
    assert (
        "no run recorded a call made inside the evaluator acme.scored:score, so none was marked "
        "as the scorer's; name the module its caller looks it up in, or remove evaluator"
    ) in result.out
    # One that ran gives no such note.
    ran = run(project, fake_openai(READS_ONCE))
    assert "no run recorded a call made inside the evaluator" not in ran.out


@pytest.mark.design("evaluator.outside_imports")
def test_an_evaluator_outside_the_allowed_imports_is_never_imported() -> None:
    plan = dataclasses.replace(
        planner.Plan("run-1", "t", "baseline", (), (), (), (), 60.0),
        evaluator="elsewhere.score:run",
    )
    assert bootstrap.outside(plan, ["acme."]) == "elsewhere.score:run"
    assert (
        bootstrap.outside(dataclasses.replace(plan, evaluator="acme.scored:score"), ["acme."])
        is None
    )


@pytest.mark.design("evaluator.mark_is_reset")
def test_the_mark_is_set_while_the_evaluator_runs_and_reset_after_it_returns_or_raises() -> None:
    seen: list[bool] = []

    def good() -> str:
        seen.append(states.scoring())
        return "scored"

    def bad() -> None:
        seen.append(states.scoring())
        raise ValueError("no")

    assert tool_gate.evaluating(good)() == "scored"
    with pytest.raises(ValueError):
        tool_gate.evaluating(bad)()
    assert seen == [True, True] and not states.scoring()

    async def later() -> str:
        seen.append(states.scoring())
        return "scored"

    async def later_bad() -> None:
        seen.append(states.scoring())
        raise ValueError("no")

    assert asyncio.run(tool_gate.evaluating(later)()) == "scored"
    with pytest.raises(ValueError):
        asyncio.run(tool_gate.evaluating(later_bad)())
    assert seen[-2:] == [True, True] and not states.scoring()
    assert states.EVALUATING.get() is None


@pytest.mark.design("evaluator.pool_leak")
def test_a_pool_first_used_inside_the_scorer_does_not_keep_the_mark() -> None:
    """A worker started inside the scorer may copy its context for good, as 3.14 does under
    thread_inherit_context. The scope is inactive once the scorer returns, so it reads as the
    agent's: a leak can show a scorer's call as the agent's, and never hide the agent's."""
    pool = ThreadPoolExecutor(1)
    try:
        inside = tool_gate.evaluating(lambda: pool.submit(states.scoring).result())()
        assert inside is True
        assert pool.submit(states.scoring).result() is False
    finally:
        pool.shutdown()


@pytest.mark.design("evaluator.pool_leak_inherit")
@pytest.mark.slow
@pytest.mark.skipif(sys.version_info < (3, 14), reason="thread_inherit_context is 3.14's")
def test_the_pool_leak_is_closed_under_thread_inherit_context() -> None:
    code = (
        "from concurrent.futures import ThreadPoolExecutor\n"
        "from scrimmage import state, tool_gate\n"
        "pool = ThreadPoolExecutor(1)\n"
        "tool_gate.evaluating(lambda: pool.submit(lambda: None).result())()\n"
        "print(pool.submit(state.scoring).result())\n"
        "pool.shutdown()\n"
    )
    done = subprocess.run(
        [sys.executable, "-X", "thread_inherit_context=1", "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "False"


@pytest.mark.design("evaluator.threads_carry")
def test_a_thread_and_a_pool_task_the_scorer_starts_are_marked_and_others_are_not() -> None:
    seen: dict[str, bool] = {}
    early = ThreadPoolExecutor(1)
    early.submit(lambda: None).result()  # a worker the agent started before the scorer

    def thread(name: str) -> None:
        seen[name] = states.scoring()

    def score() -> None:
        started = threading.Thread(target=thread, args=("thread",))
        started.start()
        started.join()
        seen["early pool"] = early.submit(states.scoring).result()
        with ThreadPoolExecutor(1) as late:
            seen["new pool"] = late.submit(states.scoring).result()

    try:
        tool_gate.evaluating(score)()
        after = threading.Thread(target=thread, args=("after",))
        after.start()
        after.join()
        assert seen == {"thread": True, "early pool": True, "new pool": True, "after": False}
        assert early.submit(states.scoring).result() is False
        assert (threading.Thread.start, ThreadPoolExecutor.submit) == ORIGINAL
    finally:
        early.shutdown()


@pytest.mark.design("evaluator.config")
def test_the_evaluator_is_read_as_an_import_path_and_refused_on_a_service() -> None:
    agent = read_agent({"function": "a.b:c", "evaluator": "tau2.evaluator.evaluator:evaluate"})
    assert agent.evaluator == "tau2.evaluator.evaluator:evaluate"
    assert "tau2." in agent.allowed_imports()
    assert read_agent({"function": "a.b:c"}).evaluator is None
    with pytest.raises(ConfigError, match="evaluator"):
        read_agent({"function": "a.b:c", "evaluator": "not a path"})
    with pytest.raises(ConfigError, match="evaluator: is the same function as function"):
        read_agent({"function": "a.b:c", "evaluator": "a.b:c"})
    with pytest.raises(ConfigError, match="evaluator: works only with function or command"):
        read_agent({"service": "http://127.0.0.1:8000/ask", "evaluator": "a.b:c"})
