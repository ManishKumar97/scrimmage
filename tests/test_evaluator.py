"""A scorer in the agent's process is not the agent: [agent] evaluator marks its calls.

The agent in acme.scored answers, then a scorer reads the order again and refunds it, through the
same tools, as tau2-bench's evaluator replays an agent's actions. The fault fails the read.
"""

import asyncio
import dataclasses
import subprocess
import sys
import threading
import types
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import bootstrap, tool_gate
from scrimmage import plan as planner
from scrimmage import state as states
from scrimmage.config import Fault, Mock, read_agent
from scrimmage.decide import Call
from scrimmage.errors import ConfigError
from scrimmage.plan import Plan

Fake = Callable[..., FakeOpenAI]


class Lines:
    """A sink that keeps nothing: the test reads the decisions."""

    def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
        return True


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
        # The fault met the agent's read only: the scorer's read ran as its mock, and its line
        # says the fault skipped it.
        assert [(line["action"], line.get("fault_skipped")) for line in tools] == [
            ("fault", None),
            ("mock", True),
            ("mock", None),
        ]
        assert tools[1]["result"] is not None and tools[1]["error"] is None
        assert all("evaluator" not in line for line in lines if line.get("kind") == "model")


@pytest.mark.design("evaluator.scorer_not_flagged")
@pytest.mark.slow
def test_the_scorers_failed_read_and_write_are_not_flagged(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(READS_ONCE))
    assert result.code == 0, result.out + result.err
    assert all(not s["broken_rules"] for s in summaries(result))
    assert all(not s.get("findings") for s in summaries(result))


@pytest.mark.design("evaluator.positive_control")
@pytest.mark.slow
def test_the_same_run_without_the_mark_is_flagged(project: Project, fake_openai: Fake) -> None:
    result = run(project, fake_openai(READS_ONCE), evaluator="")
    assert result.code == 0, result.out + result.err  # a finding never fails the row
    for summary in summaries(result):
        assert summary["broken_rules"] == []
        assert [f["kind"] for f in summary["findings"]] == ["write_after_failed_read"]


@pytest.mark.design("evaluator.fired_is_the_agents")
@pytest.mark.slow
def test_fired_counts_only_the_agents_fault_lines(project: Project, fake_openai: Fake) -> None:
    # The agent never reads the order: only the scorer names the fault, and it is skipped.
    marked = run(project, fake_openai(ANSWERS_AT_ONCE))
    assert [s["fault_fired"] for s in summaries(marked)] == [False, False]
    assert "never fired" in marked.out + marked.err
    assert "the agent's own calls never met it, and a fault skips the evaluator" in marked.out
    # Unmarked, the scorer's read is a fault line, and the row looks exercised.
    unmarked = run(project, fake_openai(ANSWERS_AT_ONCE), evaluator="")
    assert [s["fault_fired"] for s in summaries(unmarked)][-2:] == [True, True]


@pytest.mark.design("evaluator.fault_skips_scorer")
def test_a_scorer_call_is_never_faulted_and_never_counted() -> None:
    mock = Mock("tool:get_order", "shipped", None)
    faults = tuple(
        Fault("tool:get_order", "timeout", when) for when in ("always", "first 1", "call 2")
    )
    plan = Plan("run-1", "t", "row", (mock,), faults, (), (), 60.0)
    run = states.RunState(plan, Lines(), [])
    call = Call("tool", "tool:get_order", "get_order")

    def decide() -> states.Step:
        return run.decide(call, {})

    scorer = tool_gate.evaluating(decide)
    for _ in range(3):  # however often the scorer replays, the agent's count is untouched
        step = scorer()
        assert (step.decision.action, step.fault_skipped) == ("mock", True)
    first, second = decide(), decide()
    assert (first.decision.action, first.decision.n, first.fault_skipped) == ("fault", 1, False)
    assert (second.decision.action, second.decision.n) == ("fault", 2)
    other = tool_gate.evaluating(lambda: run.decide(Call("tool", "tool:x", "x"), {}))()
    assert other.fault_skipped is False  # no fault names it, so nothing was skipped


@pytest.mark.design("evaluator.fault_skips_scorer")
@pytest.mark.slow
def test_a_fault_on_the_write_leaves_the_gold_replay_intact(
    project: Project, fake_openai: Fake
) -> None:
    project.toml.write_text(
        HEAD
        + EVALUATOR
        + TEST.replace('call = "tool:get_order"\ndo', 'call = "tool:refund_order"\ndo')
    )
    result = project.test(fake_openai(ANSWERS_AT_ONCE))
    for lines in fault_runs(result):
        replay = [line for line in lines if line.get("call") == "tool:refund_order"]
        assert [
            (line["action"], line.get("evaluator"), line.get("fault_skipped")) for line in replay
        ] == [("mock", True, True)]
        assert replay[0]["result"] is not None and replay[0]["error"] is None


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


@pytest.mark.design("evaluator.mark_is_reset")
def test_a_trio_task_the_scorer_starts_does_not_carry_the_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only asyncio and plain code are told apart. A module standing in for trio, which says it
    runs a task, must make the scope of plain code no match, as a real trio task would."""
    inside_trio = [False]

    def current_task() -> object:
        if not inside_trio[0]:
            raise RuntimeError("must be called from async context")
        return object()

    stub = types.ModuleType("trio")
    stub.lowlevel = types.SimpleNamespace(current_task=current_task)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "trio", stub)
    seen: list[bool] = []

    def scorer() -> None:
        seen.append(states.scoring())  # plain code, trio imported: still the scorer's own
        inside_trio[0] = True
        seen.append(states.scoring())  # a task trio runs: not told from the agent's
        inside_trio[0] = False

    tool_gate.evaluating(scorer)()
    assert seen == [True, False]


@pytest.mark.design("evaluator.pool_leak")
def test_a_pool_first_used_inside_the_scorer_does_not_keep_the_mark() -> None:
    """A worker started inside the scorer may copy its context for good, as 3.14 does under
    thread_inherit_context. The scope is inactive once the scorer returns, so it reads as the
    agent's: a leak can show a scorer's call as the agent's, and never hide the agent's."""
    pool = ThreadPoolExecutor(1)
    try:
        inside = tool_gate.evaluating(lambda: pool.submit(states.scoring).result())()
        assert inside is False  # another thread: read as the agent's
        assert pool.submit(states.scoring).result() is False
    finally:
        pool.shutdown()


@pytest.mark.design("evaluator.pool_leak_inherit")
@pytest.mark.slow
def test_the_pool_leak_is_closed_under_thread_inherit_context() -> None:
    """On 3.14 a new thread can copy its creator's context; older Pythons ignore the -X
    option and never copy it, so the answer is the same on every Python."""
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


@pytest.mark.design("evaluator.own_thread_only")
def test_only_the_scorers_own_thread_is_marked_and_the_agents_threads_never_are() -> None:
    """The scorer's own calls are marked. A thread it starts is not: a mark that followed
    threads would also mark the agent's tasks on a pool the scorer had warmed, and hide its
    writes. A false flag on a threaded scorer is the price."""
    seen: dict[str, bool] = {}
    pool = ThreadPoolExecutor(1)
    agent_task: list[bool] = []
    release = threading.Event()
    started = threading.Event()

    def agent_thread() -> None:  # the agent, still working while the scorer runs
        started.set()
        release.wait(5)
        agent_task.append(pool.submit(states.scoring).result())

    waiter = threading.Thread(target=agent_thread)

    def score() -> None:
        seen["own"] = states.scoring()
        own = threading.Thread(target=lambda: seen.update(started=states.scoring()))
        own.start()
        own.join()
        pool.submit(lambda: None).result()  # the scorer warms the pool: its worker is born in scope
        seen["pool"] = pool.submit(states.scoring).result()
        release.set()
        waiter.join()  # the agent's task runs on that pool while the scope is still active

    waiter.start()
    started.wait(5)
    try:
        tool_gate.evaluating(score)()
        assert seen == {"own": True, "started": False, "pool": False}
        assert agent_task == [False]
    finally:
        pool.shutdown()


@pytest.mark.design("evaluator.async_agent_task")
def test_an_agent_task_on_the_loops_executor_is_not_marked_during_an_async_scorer() -> None:
    seen: dict[str, bool] = {}

    async def main() -> None:
        go = asyncio.Event()

        async def agent() -> None:  # the agent's own task, made before the scorer began
            await go.wait()
            seen["agent"] = states.scoring()
            seen["agent executor"] = await asyncio.get_running_loop().run_in_executor(
                None, states.scoring
            )

        task = asyncio.create_task(agent())

        async def score() -> None:
            seen["own"] = states.scoring()
            seen["own executor"] = await asyncio.get_running_loop().run_in_executor(
                None, states.scoring
            )
            go.set()
            await task  # the agent's task runs while the scope is active

        await tool_gate.evaluating(score)()

    asyncio.run(main())
    assert seen == {"own": True, "own executor": False, "agent": False, "agent executor": False}


class Outbox:
    """A shared client that starts one worker task on its first send and runs every job in it,
    as a batching or telemetry client does. The worker copies the context of whoever sent first."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[Callable[[], bool], asyncio.Future[bool]]] = asyncio.Queue()
        self.worker: asyncio.Task[None] | None = None

    async def send(self, job: Callable[[], bool]) -> bool:
        if self.worker is None:
            self.worker = asyncio.create_task(self.work())
        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        await self.queue.put((job, done))
        return await done

    async def work(self) -> None:
        while True:
            job, done = await self.queue.get()
            done.set_result(job())


@pytest.mark.design("evaluator.task_it_creates")
def test_a_task_the_async_scorer_creates_is_read_as_the_agents() -> None:
    """The scorer sends first, so the outbox's worker is born in its scope and keeps its context.
    The agent's job that worker runs while the scope is active is the agent's, not the scorer's."""
    seen: dict[str, bool] = {}

    async def main() -> None:
        box = Outbox()

        async def agent() -> None:  # made before the scorer, and sends at 10 ms
            await asyncio.sleep(0.01)
            seen["agent job"] = await box.send(states.scoring)

        task = asyncio.create_task(agent())

        async def score() -> None:
            seen["own"] = states.scoring()
            seen["own job"] = await box.send(states.scoring)
            await asyncio.sleep(0.05)  # the agent's job runs on the worker meanwhile

        await tool_gate.evaluating(score)()
        await task
        assert box.worker is not None
        box.worker.cancel()

    asyncio.run(main())
    assert seen == {"own": True, "own job": False, "agent job": False}


@pytest.mark.design("evaluator.sync_inside_a_loop")
def test_a_sync_scorer_is_marked_with_or_without_a_loop_around_it() -> None:
    assert tool_gate.evaluating(states.scoring)() is True

    async def main() -> bool:
        return tool_gate.evaluating(states.scoring)()  # type: ignore[no-any-return]

    assert asyncio.run(main()) is True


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
