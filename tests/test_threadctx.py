"""In a service, a call made from any thread, pool or task belongs to the right run."""

import asyncio
import contextvars
import gc
import multiprocessing.pool
import threading
import weakref
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import anyio.to_thread
import httpx2
import pytest
import uvloop

from scrimmage import http_gate, process_gate, runner, state, threadctx, tool_gate
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from test_http_gate import Budget
from test_service_units import PLAIN, Sink, joined, plain, sink_of

INHERITS = threadctx.inherits()
TEAM: contextvars.ContextVar[str] = contextvars.ContextVar("team_variable", default="unset")
TRACES = "http:telemetry.test POST /v1/traces"
CHAT = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}
CHAT_REPLY = {
    "id": "c",
    "object": "chat.completion",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


@pytest.fixture
def service() -> Iterator[state.ProcessState]:
    """A service process that is ready for requests."""
    process = state.ProcessState(service=True)
    process.stop = lambda message: pytest.fail(message)
    process.listening = True
    state.install_process(process)
    threadctx.install(process)
    process_gate.install_service()
    process_gate.start_tracker()
    yield process
    state.install_process(None)


@pytest.fixture
def web(service: state.ProcessState) -> httpx2.Client:
    """A gated web client. Every address answers, and nothing leaves this process."""
    http_gate.patch(httpx2, http_gate.Context(service, Budget(), None, service.stop))

    def answer(request: httpx2.Request) -> httpx2.Response:
        is_chat = request.url.path.endswith("/chat/completions")
        return httpx2.Response(200, json=CHAT_REPLY if is_chat else {"ok": True})

    return httpx2.Client(transport=httpx2.MockTransport(answer))


@pytest.fixture
def loop() -> Iterator[asyncio.AbstractEventLoop]:
    with asyncio.Runner() as runner:  # cancels any task left on the loop
        threadctx.watch_loop(runner.get_loop())
        yield runner.get_loop()


@pytest.fixture
def loop_thread(loop: asyncio.AbstractEventLoop) -> Iterator[threading.Thread]:
    """The thread that runs the loop, as a server does."""
    thread = threading.Thread(target=loop.run_forever)
    thread.start()
    yield thread
    loop.call_soon_threadsafe(loop.stop)
    thread.join()


def a_run(
    process: state.ProcessState,
    name: str,
    *,
    real: tuple[str, ...] = (),
    background: tuple[str, ...] = (),
) -> state.RunState:
    plan = Plan(name, "t", "baseline", (), (), (), real, 60.0, background_real=background)
    sink = Sink()
    run = state.RunState(plan, sink, [], blobs=sink, process=process)
    process.register(run)
    return run


def close(run: state.RunState) -> None:
    run.entry_done = True
    run.run_closed()
    run.process.unregister(run)


def owner() -> object:
    """What the code that calls this belongs to."""
    found = state.current()
    if found is None:
        return state.SLOT.get()
    if isinstance(found, state.Orphan):
        return f"lost by {found.name}"
    if isinstance(found, state.Outside):
        return "outside any request"
    return found.name


def in_thread(function: Callable[[], object], **options: Any) -> object:
    """Run the function in a new thread and return its result."""
    results: list[object] = []
    thread = threading.Thread(target=lambda: results.append(function()), **options)
    thread.start()
    thread.join()
    return results[0]


write_order = tool_gate.gate(lambda order: f"wrote {order}", "write_order")


def try_write() -> str:
    try:
        return write_order("1")
    except ScrimmageRefused as refusal:
        return f"refused: {refusal}"


@pytest.mark.with_inherit_context_flag
@pytest.mark.skipif(INHERITS, reason="under thread_inherit_context the stdlib copies them")
def test_a_thread_belongs_to_its_run_and_does_not_get_the_teams_variables(
    service: state.ProcessState,
) -> None:
    context = joined(a_run(service, "run-a"))
    context.run(TEAM.set, "mine")
    assert context.run(in_thread, lambda: (owner(), TEAM.get())) == ("run-a", "unset")


@pytest.mark.needs_inherit_context
@pytest.mark.skipif(not INHERITS, reason="needs Python 3.14 with -X thread_inherit_context=1")
def test_inherit_context_on_3_14_keeps_the_teams_variables(service: state.ProcessState) -> None:
    context = joined(a_run(service, "run-a"))
    context.run(TEAM.set, "mine")
    assert context.run(in_thread, lambda: (owner(), TEAM.get())) == ("run-a", "mine")


@pytest.mark.needs_python(min=(3, 14), reason="Thread(context=...) is new in Python 3.14")
def test_a_thread_given_its_own_context_keeps_it_and_its_write_is_refused(
    service: state.ProcessState,
) -> None:
    run = a_run(service, "run-a")
    given = contextvars.Context()
    given.run(TEAM.set, "mine")
    result = joined(run).run(in_thread, lambda: (TEAM.get(), try_write()), context=given)
    assert isinstance(result, tuple)
    assert result[0] == "mine"
    assert "outside that run's context" in result[1]
    assert [line["reason"] for line in sink_of(run).lines] == ["orphan"]


def test_a_write_from_a_runs_thread_that_lost_its_context_is_refused_in_that_run_only(
    service: state.ProcessState,
) -> None:
    run, other = a_run(service, "run-a"), a_run(service, "run-b")
    result = joined(run).run(in_thread, lambda: contextvars.Context().run(try_write))
    assert "outside that run's context" in str(result)
    lines = sink_of(run).lines
    assert [(line["call"], line["reason"]) for line in lines] == [("tool:write_order", "orphan")]
    assert runner.context_lost(lines)
    assert sink_of(other).lines == []


# anyio is how FastAPI runs its sync endpoints.
@pytest.mark.parametrize(
    "call_in_pool",
    [
        lambda function: asyncio.get_running_loop().run_in_executor(None, function),
        asyncio.to_thread,
        anyio.to_thread.run_sync,
    ],
    ids=["run_in_executor", "to_thread", "anyio"],
)
def test_a_pool_task_belongs_to_the_code_that_submitted_it(
    service: state.ProcessState, call_in_pool: Callable[[Callable[[], object]], Awaitable[object]]
) -> None:
    run = a_run(service, "run-a")

    async def owner_in_pool() -> object:
        return await call_in_pool(owner)

    async def submit_from_each() -> None:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
        # The run comes first, so the pool's one thread starts inside it.
        assert await asyncio.create_task(owner_in_pool(), context=joined(run)) == "run-a"
        assert threadctx.outlived(run) == []  # the pool's thread is not the run's
        assert await asyncio.create_task(owner_in_pool(), context=plain()) is PLAIN
        result = await asyncio.create_task(owner_in_pool(), context=contextvars.Context())
        assert result == "outside any request"

    asyncio.run(submit_from_each())


def test_a_thread_pool_task_belongs_to_the_code_that_submitted_it(
    service: state.ProcessState,
) -> None:
    run = a_run(service, "run-a")
    pool = joined(run).run(multiprocessing.pool.ThreadPool, 1)
    try:
        assert joined(run).run(pool.apply, owner) == "run-a"
        assert joined(run).run(pool.map, lambda _: owner(), [1, 2]) == ["run-a", "run-a"]
        assert plain().run(pool.apply, owner) is PLAIN
        assert plain().run(lambda: list(pool.imap(lambda _: owner(), [1]))) == [PLAIN]
        assert contextvars.Context().run(pool.apply, owner) == "outside any request"
        assert threadctx.outlived(run) == []  # the pool's threads are not the run's
        close(run)
        assert contextvars.Context().run(pool.apply, owner) is state.OUTSIDE
    finally:
        pool.terminate()
        pool.join()


def test_a_plain_requests_thread_is_untouched_until_that_request_ends(
    service: state.ProcessState,
) -> None:
    """A run that hands work to this thread gets the same, a gap docs/limits/agents.md names."""
    run = a_run(service, "run-a")
    request = state.Plain()
    first_write, request_ended = threading.Event(), threading.Event()
    results: list[str] = []

    def write_twice() -> None:
        results.append(try_write())
        first_write.set()
        request_ended.wait(10)
        results.append(try_write())

    thread = threading.Thread(target=write_twice)
    context = contextvars.copy_context()
    context.run(state.SLOT.set, request)
    context.run(thread.start)
    assert first_write.wait(10)
    request.done = True
    request_ended.set()
    thread.join()
    assert results[0] == "wrote 1"
    assert results[1].startswith("refused: ") and "outside any request" in results[1]
    assert [line["reason"] for line in sink_of(run).lines] == ["orphan"]


def test_threads_are_freed_without_the_garbage_collector(service: state.ProcessState) -> None:
    """A thread can hold scarce things, such as named semaphores, that must go when it ends."""

    def start_and_end_threads() -> list[weakref.ref[threading.Thread]]:
        thread = threading.Thread(target=lambda: None)
        thread.start()
        thread.join()
        before = set(threading.enumerate())
        pool = multiprocessing.pool.ThreadPool(1)
        threads = [thread, *(set(threading.enumerate()) - before)]
        pool.close()
        pool.join()
        return [weakref.ref(each) for each in threads]

    gc.collect()
    gc.disable()
    try:
        for context in (plain(), contextvars.Context()):
            threads = context.run(start_and_end_threads)
            assert len(threads) == 5  # the thread, the pool's worker and its three handlers
            assert [thread() for thread in threads] == [None] * 5
    finally:
        gc.enable()


def test_a_start_that_fails_leaves_no_wrapper_on_the_thread(service: state.ProcessState) -> None:
    def failing_start(thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    thread = threading.Thread(target=lambda: None)
    with pytest.raises(RuntimeError):
        plain().run(threadctx.start_patched(failing_start), thread)
    assert "run" not in thread.__dict__


@pytest.mark.needs_python(max=(3, 13), reason="3.14 sets the thread context and wraps no run")
def test_a_thread_whose_start_was_interrupted_still_runs_with_its_context(
    service: state.ProcessState,
) -> None:
    """Ctrl-C can interrupt Thread.start after the new thread already exists."""
    start_raised, thread_ran = threading.Event(), threading.Event()
    results: list[object] = []

    class Interrupted(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            while thread.ident is None:  # until the new thread exists
                pass
            raise KeyboardInterrupt

        def set(self) -> None:
            start_raised.wait(5)  # hold the new thread until its start has raised
            super().set()

    def keep_slot() -> None:
        results.append(state.SLOT.get())
        thread_ran.set()

    thread = threading.Thread(target=keep_slot)
    thread._started = Interrupted()  # type: ignore[attr-defined]
    with pytest.raises(KeyboardInterrupt):
        plain().run(thread.start)
    start_raised.set()
    assert thread_ran.wait(5)
    thread.join()
    assert results == [PLAIN]


def test_installing_twice_patches_threads_once(service: state.ProcessState) -> None:
    start = threading.Thread.start
    threadctx.install(service)
    assert threading.Thread.start is start


def test_an_outside_read_or_model_call_while_a_run_is_open_passes_with_a_lost_context_notice(
    service: state.ProcessState, web: httpx2.Client
) -> None:
    runs = [a_run(service, "run-a"), a_run(service, "run-b")]
    outside = contextvars.Context()
    assert outside.run(web.get, "https://stock.test/items").status_code == 200
    reply = outside.run(web.post, "https://api.openai.com/v1/chat/completions", json=CHAT)
    assert reply.json() == CHAT_REPLY
    for run in runs:
        lines = sink_of(run).lines
        assert [line["notice"] for line in lines] == ["lost_context", "lost_context"]
        assert runner.outside_entries(lines) == ["http:stock.test GET /items", "model:openai"]
        assert runner.context_lost(lines)


def test_an_outside_write_while_a_run_is_open_is_refused_in_every_open_run_and_one_with_none_open_runs(  # noqa: E501
    service: state.ProcessState, web: httpx2.Client
) -> None:
    runs = [a_run(service, "run-a"), a_run(service, "run-b")]
    outside = contextvars.Context()
    with pytest.raises(ScrimmageRefused, match="background_real"):
        outside.run(write_order, "1")
    for run in runs:
        lines = sink_of(run).lines
        assert [(x["call"], x["reason"]) for x in lines] == [("tool:write_order", "orphan")]
        assert runner.outside_entries(lines) == ["tool:write_order"]
        close(run)
    assert outside.run(write_order, "1") == "wrote 1"
    assert outside.run(web.post, "https://audit.test/log").status_code == 200


def test_an_outside_write_listed_under_background_real_passes_and_one_under_real_alone_does_not(
    service: state.ProcessState, web: httpx2.Client
) -> None:
    run = a_run(service, "run-a", real=("http:audit.test",), background=(TRACES,))
    outside = contextvars.Context()
    assert outside.run(web.post, "https://telemetry.test/v1/traces").status_code == 200
    lines = sink_of(run).lines
    assert [line["notice"] for line in lines] == ["background"]
    assert not runner.context_lost(lines)

    with pytest.raises(ScrimmageRefused, match=r'add "http:audit\.test POST /log"'):
        outside.run(web.post, "https://audit.test/log")
    assert lines[1]["reason"] == "orphan"
    assert runner.outside_entries(lines) == ["http:audit.test POST /log"]


def test_background_real_lets_an_outside_call_through_and_never_a_call_inside_a_run(
    service: state.ProcessState, web: httpx2.Client
) -> None:
    run = a_run(service, "run-a", background=(TRACES,))
    with pytest.raises(ScrimmageRefused, match="can change data"):
        joined(run).run(web.post, "https://telemetry.test/v1/traces")
    assert not runner.context_lost(sink_of(run).lines)
    reply = contextvars.Context().run(web.post, "https://telemetry.test/v1/traces")
    assert reply.status_code == 200


def test_an_outside_post_to_an_app_in_this_process_is_no_write_and_one_to_a_mock_is(
    service: state.ProcessState, web: httpx2.Client
) -> None:
    async def asgi(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"in process"})

    def wsgi(environ: Any, start: Any) -> list[bytes]:
        start("200 OK", [])
        return [b"in process"]

    async def post_to_asgi() -> str:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(asgi)) as client:
            return (await client.post("http://app.test/orders")).text

    run = a_run(service, "run-a")
    outside = contextvars.Context()
    assert outside.run(asyncio.run, post_to_asgi()) == "in process"
    wsgi_client = httpx2.Client(transport=httpx2.WSGITransport(wsgi))
    assert outside.run(wsgi_client.post, "http://app.test/orders").text == "in process"
    assert sink_of(run).lines == []
    with pytest.raises(ScrimmageRefused, match="outside any request"):
        outside.run(web.post, "https://stock.test/orders")


@pytest.mark.parametrize("kind", ["thread", "asyncio task"])
def test_a_worker_of_an_ended_run_is_refused_and_the_next_run_names_it(
    service: state.ProcessState, loop: asyncio.AbstractEventLoop, kind: str
) -> None:
    run = a_run(service, "run-a")
    run_ended = threading.Event()
    results: list[str] = []

    def write_late() -> None:
        run_ended.wait(10)
        results.append(try_write())

    async def write_late_in_task() -> None:
        write_late()

    if kind == "thread":
        thread = threading.Thread(target=write_late, name="batcher")
        joined(run).run(thread.start)
        close(run)
        run_ended.set()
        thread.join()
    else:
        task = joined(run).run(loop.create_task, write_late_in_task(), name="batcher")
        close(run)
        run_ended.set()
        loop.run_until_complete(task)
    assert results[0].startswith("refused: ") and "has ended" in results[0]

    next_run = a_run(service, "run-b")
    service.claimed(next_run)
    [notice] = sink_of(next_run).lines
    assert notice["notice"] == "structure"
    assert f"{kind} 'batcher' started in this run" in str(notice["message"])
    assert "start it in lifespan" in str(notice["message"])
    assert plain().run(try_write) == "wrote 1"


def test_a_call_before_its_request_returned_marks_no_worker_as_left_over(
    service: state.ProcessState,
) -> None:
    run = a_run(service, "run-a")
    assert "neither mocked" in joined(run).run(try_write)
    # The record is closed, but the request is still running a background task.
    late = a_run(service, "run-b")
    late.run_closed()
    assert "has ended" in joined(late).run(try_write)
    assert service.stale_worker is None


def test_a_thread_or_task_that_outlives_its_run_is_named_in_that_runs_record(
    service: state.ProcessState,
    loop: asyncio.AbstractEventLoop,
    loop_thread: threading.Thread,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = a_run(service, "run-a")
    release = threading.Event()
    tasks: list[asyncio.Task[None]] = []  # the loop itself keeps only a weak reference
    thread = threading.Thread(target=release.wait, args=(10,), name="lazy")
    joined(run).run(thread.start)

    async def start_task() -> None:
        tasks.append(asyncio.create_task(asyncio.sleep(60), name="lingers"))

    # run_coroutine_threadsafe makes its task in the context of the thread that calls it.
    joined(run).run(asyncio.run_coroutine_threadsafe, start_task(), loop).result(10)

    threads_that_read: list[threading.Thread] = []
    all_tasks = asyncio.all_tasks

    def watched_all_tasks(of: Any) -> Any:
        threads_that_read.append(threading.current_thread())
        return all_tasks(of)

    monkeypatch.setattr(asyncio, "all_tasks", watched_all_tasks)
    threadctx.close_run(run)
    release.set()
    thread.join()

    messages = [str(line["message"]) for line in sink_of(run).lines]
    assert len(messages) == 2
    assert messages[0].startswith("thread 'lazy' started in this run and outlived it")
    assert messages[1].startswith("asyncio task 'lingers' started in this run and outlived it")
    assert {line["notice"] for line in sink_of(run).lines} == {"structure"}
    assert not runner.context_lost(sink_of(run).lines)
    if threadctx.GETS_CONTEXT:  # another thread could read the tasks while they change
        assert threads_that_read == [loop_thread]


@pytest.mark.needs_python(max=(3, 11), reason="only Python 3.11 cannot read a task's context")
def test_uvloop_on_3_11_is_refused_and_the_message_names_loop_asyncio(
    service: state.ProcessState, loop: asyncio.AbstractEventLoop
) -> None:
    assert threadctx.check_loop(loop) is None
    with asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner:
        assert "--loop asyncio" in str(threadctx.check_loop(runner.get_loop()))


@pytest.mark.needs_python(min=(3, 12), reason="uvloop is refused on Python 3.11")
def test_a_task_on_uvloop_that_outlives_its_run_is_named(service: state.ProcessState) -> None:
    run = a_run(service, "run-a")
    with asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner:
        loop = runner.get_loop()
        assert threadctx.check_loop(loop) is None
        threadctx.watch_loop(loop)
        # Held in a name, as the loop itself keeps only a weak reference to it.
        _task = joined(run).run(loop.create_task, asyncio.sleep(60), name="lingers")
        assert threadctx.outlived(run) == ["asyncio task 'lingers'"]
