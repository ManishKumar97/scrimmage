"""Nothing a service run does may reach another process unless the test lists it.

Each call that must be refused would write a file or send data, and the tests check that it did
not. Code in the body of a test runs outside any request, as a background job does.
"""

import asyncio
import collections
import contextvars
import ctypes.util
import functools
import gc
import io
import json
import multiprocessing
import multiprocessing.managers
import multiprocessing.pool
import multiprocessing.queues
import multiprocessing.util
import os
import pickle
import pty
import queue as threads_queue
import shlex
import shutil
import subprocess
import sys
import threading
import types
import warnings
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, process
from multiprocessing import resource_tracker
from multiprocessing.reduction import ForkingPickler
from pathlib import Path
from typing import Any

import jsonschema
import mcp.client.stdio
import pytest
from joblib.externals.loky import get_reusable_executor
from joblib.externals.loky.backend.queues import Queue as LokyQueue
from uvicorn.supervisors.multiprocess import Process as UvicornWorker

import scrimmage
from scrimmage import mcp_gate, process_gate, state, threadctx
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from service_harness import eventually
from test_service_units import Sink, joined, plain, sink_of

pytestmark = pytest.mark.slow

RECORD_SCHEMA = json.loads(
    (Path(scrimmage.__file__).parent / "schemas" / "record.v1.json").read_text()
)
FORK = multiprocessing.get_context("fork")
SPAWN = multiprocessing.get_context("spawn")
TRUE, ECHO = str(shutil.which("true")), str(shutil.which("echo"))
IN_A_RUN = "inside a test run"
OUTSIDE = "outside any request"
NEVER_ALLOWED = "no run of a service may reach another process"
ANY_PROCESS = ("process:multiprocessing",)
needs_interpreters = pytest.mark.needs_python(
    min=(3, 14), reason="subinterpreters are new in Python 3.14"
)


@pytest.fixture(autouse=True)
def collected_between_tests() -> Iterator[None]:
    """On Python 3.11 and 3.12 a collection while a lock is made can warn, see gh-109629."""
    gc.collect()
    gc.disable()
    yield
    gc.enable()
    gc.collect()


@functools.cache
def add_audit_hook() -> None:
    """Only the first call adds it, because Python cannot remove an audit hook."""
    sys.addaudithook(process_gate.service_hook)


@pytest.fixture
def service() -> Iterator[state.ProcessState]:
    """A service process that is ready for requests."""
    process = state.ProcessState(service=True)
    process.stop = lambda message: pytest.fail(message)
    state.install_process(process)
    add_audit_hook()
    process_gate.install_service()
    process_gate.start_tracker()
    threadctx.install(process)
    yield process
    state.install_process(None)


@pytest.fixture
def pool(service: state.ProcessState) -> Iterator[Any]:
    """A multiprocessing pool made before any run."""
    pool: Any = FORK.Pool(1)
    yield pool
    stop = threading.Thread(target=pool.terminate, daemon=True)
    stop.start()
    stop.join(20)
    if stop.is_alive():  # a broken gate can stop the pool from ending by itself
        for worker in pool._pool:
            worker.kill()


@pytest.fixture
def executor(service: state.ProcessState) -> Iterator[Any]:
    """A process pool that a request started before any run. That request has ended."""
    executor: Any = ProcessPoolExecutor(1, mp_context=FORK)
    in_ended_request(lambda: executor.submit(os.getpid).result(10))
    manager, workers = executor._executor_manager_thread, list(executor._processes.values())
    yield executor
    executor.shutdown(wait=False, cancel_futures=True)
    manager.join(20)
    if manager.is_alive():  # a broken gate can stop the pool from ending by itself
        for worker in workers:
            worker.kill()


@pytest.fixture
def loky(service: state.ProcessState) -> Iterator[Any]:
    """The process pool that joblib uses, started like the executor above."""
    executor = get_reusable_executor(max_workers=1)
    in_ended_request(lambda: executor.submit(os.getpid).result(30))
    yield executor
    executor.shutdown(kill_workers=True)


@pytest.fixture
def queue(service: state.ProcessState) -> Iterator[Any]:
    """A queue whose feeder thread was started by a request that has ended."""
    queue = SPAWN.Queue()
    start_feeder(queue)
    yield queue
    queue.close()
    queue.join_thread()


def start_feeder(queue: Any) -> None:
    in_ended_request(lambda: queue.put("first"))
    queue.get(timeout=10)


def start_run(
    service: state.ProcessState,
    real: tuple[str, ...] = (),
    background: tuple[str, ...] = (),
    name: str = "run-0123456789ab",
) -> state.RunState:
    plan = Plan(
        name, "t", "baseline", (), (), (), real, 60.0, service=True, background_real=background
    )
    sink = Sink()
    run = state.RunState(plan, sink, [], blobs=sink, process=service)
    service.register(run)
    return run


def outside() -> contextvars.Context:
    """The context of code outside any request."""
    return contextvars.Context()


def in_ended_request(function: Callable[[], object]) -> None:
    """Call it in a plain request that then ends. Threads it started go on outside any request."""
    request = state.Plain()
    context = contextvars.copy_context()
    context.run(state.SLOT.set, request)
    context.run(function)
    request.done = True


def refusal(context: contextvars.Context, function: Callable[[], object]) -> str:
    """Call the function in this context and return why Scrimmage refused it."""
    try:
        context.run(function)
    except ScrimmageRefused as error:
        return str(error)
    return "not refused"


def refusal_here(function: Callable[[], object]) -> str:
    return refusal(contextvars.copy_context(), function)


def calls(run: state.RunState) -> list[dict[str, Any]]:
    return [line for line in sink_of(run).lines if "call" in line]


def refused_calls(run: state.RunState) -> list[str]:
    return [line["call"] for line in calls(run) if line.get("action") == "refused"]


def shell_write(path: Path) -> list[str]:
    return ["sh", "-c", f"echo x > {path}"]


def start_shell(path: Path) -> None:
    subprocess.run(shell_write(path), check=True)


def fork_and_wait(fork: Callable[[], int] = os.fork) -> int:
    """Fork a child that ends at once, so no copy of the tests goes on."""
    pid = fork()
    if pid == 0:
        os._exit(0)
    return os.waitpid(pid, 0)[1]


# Starting a program


@pytest.mark.parametrize("way", ["subprocess", "os.system", "os.posix_spawn"])
def test_every_process_start_in_a_run_is_refused_unless_listed(
    service: state.ProcessState, tmp_path: Path, way: str
) -> None:
    target = tmp_path / "written"
    command = shell_write(target)
    start = {
        "subprocess": lambda: subprocess.run(command, check=True),
        "os.system": lambda: os.system(shlex.join(command)),
        "os.posix_spawn": lambda: os.waitpid(os.posix_spawn("/bin/sh", command, os.environ), 0),
    }[way]

    run = start_run(service, real=("process:git",))
    assert 'Add "process:sh" to [agent] real' in refusal(joined(run), start)
    assert not target.exists()

    listed = start_run(service, real=("process:sh",))
    joined(listed).run(start)
    assert target.exists()


async def asyncio_exec(command: list[str]) -> None:
    await (await asyncio.create_subprocess_exec(*command)).wait()


async def asyncio_shell(command: list[str]) -> None:
    await (await asyncio.create_subprocess_shell(shlex.join(command))).wait()


def pty_spawn(command: list[str]) -> None:
    test_process = os.getpid()
    try:
        pty.spawn(command)
    finally:
        if os.getpid() != test_process:  # a child whose exec was refused must not go on
            os._exit(1)


@pytest.mark.parametrize("way", ["asyncio exec", "asyncio shell", "os.spawnv", "pty.spawn"])
def test_asyncio_os_pty_and_exec_starts_in_a_run_are_refused(
    service: state.ProcessState, tmp_path: Path, way: str
) -> None:
    target = tmp_path / "written"
    command = shell_write(target)
    start: Callable[[], object] = {
        "asyncio exec": lambda: asyncio.run(asyncio_exec(command)),
        "asyncio shell": lambda: asyncio.run(asyncio_shell(command)),
        "os.spawnv": lambda: os.spawnv(os.P_WAIT, "/bin/sh", command),
        "pty.spawn": lambda: pty_spawn(command),
    }[way]
    assert IN_A_RUN in refusal(joined(start_run(service)), start)
    assert not target.exists()


def test_os_exec_in_a_run_is_refused(service: state.ProcessState, tmp_path: Path) -> None:
    """It replaces the process that calls it, so a forked child makes the call."""
    target = tmp_path / "written"
    run = start_run(service)
    refused, not_refused = 3, 4

    def exec_in_a_child() -> int:
        pid = os.fork()
        if pid == 0:
            try:
                joined(run).run(os.execv, "/bin/sh", shell_write(target))
            except ScrimmageRefused:
                os._exit(refused)
            finally:
                os._exit(not_refused)
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])

    assert plain().run(exec_in_a_child) == refused
    assert not target.exists()


def test_a_direct_spawnv_passfds_in_a_run_is_decided(
    service: state.ProcessState, tmp_path: Path
) -> None:
    target = tmp_path / "written"
    command = [os.fsencode(word) for word in shell_write(target)]
    start = lambda: os.waitpid(multiprocessing.util.spawnv_passfds(b"/bin/sh", command, ()), 0)  # noqa: E731
    assert 'Add "process:sh"' in refusal(joined(start_run(service)), start)
    assert not target.exists()


def test_an_mcp_stdio_server_started_in_a_run_is_decided_as_its_program(
    service: state.ProcessState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stdio: Any = mcp.client.stdio
    starter = "_create_platform_compatible_process"
    monkeypatch.setattr(stdio, starter, getattr(stdio, starter))  # undoes the patch at the end
    mcp_gate.patch_stdio(stdio)
    target = tmp_path / "written"
    program, *arguments = shell_write(target)

    async def start_server() -> None:
        server = await stdio._create_platform_compatible_process(
            program, arguments, dict(os.environ)
        )
        await server.wait()

    start = lambda: asyncio.run(start_server())  # noqa: E731
    assert 'Add "process:sh"' in refusal(joined(start_run(service)), start)
    assert not target.exists()
    joined(start_run(service, real=("process:sh",))).run(start)
    assert target.exists()


def test_a_service_child_refusal_names_the_real_entry_in_the_error_setup_and_report(
    service: state.ProcessState,
) -> None:
    """The setup request and the report print the message that this record line holds."""
    run = start_run(service)
    message = (
        "git was started inside a test run, and service runs refuse every process start. "
        'Add "process:git" to [agent] real if it is safe.'
    )
    assert refusal(joined(run), lambda: subprocess.run(["git", "--version"])) == message
    [line] = calls(run)
    assert line["call"] == "process:git"
    assert line["reason"] == "service_child"
    assert line["mistake"] == message


def test_a_service_child_refusal_is_by_config_and_a_hidden_shell_out_is_a_setup_mistake(
    service: state.ProcessState,
) -> None:
    """A standard library call that starts ldconfig or gcc."""
    run = start_run(service)
    message = refusal(joined(run), lambda: ctypes.util.find_library("no-such-library"))
    assert 'Add "process:' in message
    [line] = calls(run)
    assert line["reason"] == "service_child"
    assert line["by_config"] is True


@pytest.mark.parametrize("program", ["/usr/bin/", "/tmp/a\nb", "/tmp/a\n"])
@pytest.mark.parametrize("where", [IN_A_RUN, OUTSIDE])
def test_a_program_with_no_plain_name_is_refused_and_its_line_fits_the_record_schema(
    service: state.ProcessState, program: str, where: str
) -> None:
    run = start_run(service, real=("process:uname",), background=("process:uname",))
    context = joined(run) if where == IN_A_RUN else outside()
    message = refusal(context, lambda: subprocess.run([program]))
    assert f"was started {where}" in message
    assert "no plain name that [agent] real could list" in message
    [line] = calls(run)
    assert line["call"] == "process:?"
    assert line["reason"] == ("service_child" if where == IN_A_RUN else "orphan")
    assert json.loads(line["args"]["preview"]) == {"command": shlex.join([program])}
    assert "background_entry" not in line  # no entry would let it through
    jsonschema.validate(line, RECORD_SCHEMA)


@pytest.mark.parametrize("way", ["fork", "posix_spawn", "fails"])
def test_a_listed_popen_is_one_start_and_lets_no_later_start_pass(
    service: state.ProcessState, way: str
) -> None:
    run = start_run(service, real=("process:true",))

    def popen() -> None:
        if way == "fails":
            with pytest.raises(ValueError, match="illegal environment variable name"):
                subprocess.run([TRUE], env={"A=B": "x"})
        else:  # subprocess uses posix_spawn for a full path with close_fds=False
            subprocess.run([TRUE], close_fds=way == "fork", check=True)

    def spawn(program: str) -> None:
        os.waitpid(os.posix_spawn(program, [TRUE], os.environ), 0)

    joined(run).run(popen)
    joined(run).run(spawn, TRUE)
    assert [line["call"] for line in calls(run)] == ["process:true", "process:true"]
    joined(run).run(popen)
    assert "echo was started inside a test run" in refusal(joined(run), lambda: spawn(ECHO))


# Forks and multiprocessing processes


def test_a_fork_in_a_service_run_is_refused_and_outside_a_run_is_untouched(
    service: state.ProcessState,
) -> None:
    run = start_run(service)
    assert plain().run(fork_and_wait) == 0
    assert calls(run) == []
    assert "os.fork was used inside a test run" in refusal(joined(run), fork_and_wait)
    assert calls(run)[0]["reason"] == "service_child"


def test_forkpty_in_a_run_is_refused(service: state.ProcessState) -> None:
    fork = lambda: fork_and_wait(lambda: os.forkpty()[0])  # noqa: E731
    assert IN_A_RUN in refusal(joined(start_run(service)), fork)


def test_a_listed_fork_entry_never_lets_a_fork_through(service: state.ProcessState) -> None:
    run = start_run(service, real=("process:fork",))
    assert NEVER_ALLOWED in refusal(joined(run), fork_and_wait)


@pytest.mark.parametrize("method", ["fork", "spawn", "forkserver"])
def test_a_multiprocessing_process_started_in_a_run_is_refused(
    service: state.ProcessState, tmp_path: Path, method: str
) -> None:
    target = tmp_path / "written"
    context: Any = multiprocessing.get_context(method)
    child = context.Process(target=target.touch)
    run = start_run(service)
    assert "BaseProcess.start was used inside a test run" in refusal(joined(run), child.start)
    assert not target.exists()


def test_a_manager_started_or_sent_to_in_a_run_is_refused(
    service: state.ProcessState, tmp_path: Path
) -> None:
    class Writer(multiprocessing.managers.BaseManager):
        pass

    Writer.register("write", callable=Path.touch)
    target = tmp_path / "written"
    with Writer(ctx=FORK) as manager:
        send = lambda: manager.write(target)  # type: ignore[attr-defined]  # noqa: E731
        assert IN_A_RUN in refusal(joined(start_run(service)), send)
        assert not target.exists()
        assert IN_A_RUN in refusal(joined(start_run(service)), Writer(ctx=FORK).start)


@pytest.mark.parametrize("way", ["Process.start", "Connection.send", "os.fork"])
def test_a_process_start_or_send_outside_any_request_meets_the_outside_rules(
    service: state.ProcessState, tmp_path: Path, way: str
) -> None:
    target = tmp_path / "written"
    receiver, sender = SPAWN.Pipe()
    act: Callable[[], object] = {
        "Process.start": SPAWN.Process(target=target.touch).start,
        "Connection.send": lambda: sender.send("from outside"),
        "os.fork": fork_and_wait,
    }[way]
    run = start_run(service)
    assert OUTSIDE in refusal(outside(), act)
    assert [line["reason"] for line in calls(run)] == ["orphan"]
    assert not receiver.poll()
    assert not target.exists()


# Sends to another process


@pytest.mark.parametrize(
    "way",
    [
        "Queue.put_nowait",
        "JoinableQueue.put",
        "SimpleQueue.put",
        "Connection.send",
        "Connection.send_bytes",
    ],
)
def test_multiprocessing_send_points_refuse_under_a_run(
    service: state.ProcessState, way: str
) -> None:
    queue, joinable, simple = SPAWN.Queue(), SPAWN.JoinableQueue(), SPAWN.SimpleQueue()
    receiver, sender = SPAWN.Pipe()
    send: Callable[[bytes], object]
    receive: Callable[[], object]
    send, receive = {
        "Queue.put_nowait": (queue.put_nowait, lambda: queue.get(timeout=10)),
        "JoinableQueue.put": (joinable.put, lambda: joinable.get(timeout=10)),
        "SimpleQueue.put": (simple.put, simple.get),
        "Connection.send": (sender.send, receiver.recv),
        "Connection.send_bytes": (sender.send_bytes, receiver.recv_bytes),
    }[way]
    run = start_run(service)
    assert IN_A_RUN in refusal(joined(run), lambda: send(b"from the run"))
    plain().run(send, b"from a plain request")
    assert receive() == b"from a plain request"


def test_a_listed_entry_never_lets_a_send_to_another_process_through(
    service: state.ProcessState,
) -> None:
    _receiver, sender = SPAWN.Pipe()
    child = SPAWN.Process(target=os.getpid)
    for act in (lambda: sender.send("from the run"), child.start):
        run = start_run(service, real=ANY_PROCESS)
        assert NEVER_ALLOWED in refusal(joined(run), act)


def test_a_refused_send_keeps_nothing_of_the_buffer_it_was_given(
    service: state.ProcessState,
) -> None:
    """An error in a reference cycle would hold the buffer until the garbage collector runs."""
    _receiver, sender = SPAWN.Pipe()
    buffer = io.BytesIO(b"from the run")
    run = start_run(service)
    assert IN_A_RUN in refusal(joined(run), lambda: sender.send_bytes(buffer.getbuffer()))
    buffer.close()  # raises BufferError while a view of it is still held


# Process pools

POOL_TASKS: dict[str, Callable[[Any, Path], object]] = {
    "apply_async": lambda pool, path: pool.apply_async(path.touch).get(10),
    "map_async": lambda pool, path: pool.map_async(Path.touch, [path]).get(10),
    "imap": lambda pool, path: pool.imap(Path.touch, [path]).next(10),
    "imap_unordered": lambda pool, path: pool.imap_unordered(Path.touch, [path]).next(10),
}


def submit_write(executor: Any, path: Path) -> object:
    return executor.submit(path.touch).result(10)


@pytest.mark.parametrize("method", ["submit", *POOL_TASKS])
def test_a_process_pool_made_before_the_run_is_refused_under_a_run(
    service: state.ProcessState, pool: Any, executor: Any, tmp_path: Path, method: str
) -> None:
    def send(path: Path) -> object:
        if method == "submit":
            return submit_write(executor, path)
        return POOL_TASKS[method](pool, path)

    run = start_run(service)
    assert IN_A_RUN in refusal(joined(run), lambda: send(tmp_path / "run"))
    # A plain request's task still runs, and it does not wake a task that the run left behind.
    plain().run(send, tmp_path / "plain")
    assert [path.name for path in tmp_path.iterdir()] == ["plain"]
    assert len(calls(run)) == 1


def test_a_process_pool_used_outside_any_request_needs_background_real(
    service: state.ProcessState, pool: Any, executor: Any, tmp_path: Path
) -> None:
    target = tmp_path / "written"
    uses: list[Callable[[], object]] = [
        lambda: submit_write(executor, target),
        lambda: POOL_TASKS["apply_async"](pool, target),
    ]
    run = start_run(service)
    for use in uses:
        message = refusal(outside(), use)
        assert OUTSIDE in message
        assert "background_real" in message
    assert [line["reason"] for line in calls(run)] == ["orphan", "orphan"]
    assert not target.exists()
    service.unregister(run)

    start_run(service, background=ANY_PROCESS)
    for use in uses:
        outside().run(use)
        target.unlink()


def test_making_a_process_pool_outside_any_request_needs_background_real(
    service: state.ProcessState, tmp_path: Path
) -> None:
    target = tmp_path / "written"

    def use_new_pools() -> None:
        with FORK.Pool(1, initializer=target.touch) as pool:
            pool.apply_async(os.getpid).get(10)
        with ProcessPoolExecutor(1, mp_context=FORK) as executor:
            executor.submit(os.getpid).result(10)

    run = start_run(service)
    assert OUTSIDE in refusal(outside(), use_new_pools)
    assert not target.exists()
    service.unregister(run)

    listed = start_run(service, background=ANY_PROCESS)
    outside().run(use_new_pools)
    assert target.exists()
    assert refused_calls(listed) == []


@pytest.mark.parametrize("stop", ["close", "terminate"])
def test_a_process_pools_stop_under_a_run_is_refused_and_leaves_the_pool_as_it_was(
    service: state.ProcessState, pool: Any, stop: str
) -> None:
    run = start_run(service)
    assert IN_A_RUN in refusal(joined(run), getattr(pool, stop))
    assert plain().run(lambda: pool.apply_async(len, ("abc",)).get(10)) == 3


def test_executor_shutdown_inside_a_run_is_refused(
    service: state.ProcessState, executor: Any
) -> None:
    run = start_run(service)
    assert IN_A_RUN in refusal(joined(run), executor.shutdown)
    assert plain().run(lambda: executor.submit(len, "abc").result(10)) == 3


def test_a_process_pool_can_be_stopped_outside_any_request(
    service: state.ProcessState, pool: Any, executor: Any
) -> None:
    """A service does this in its shutdown."""
    run = start_run(service)
    outside().run(executor.shutdown)
    outside().run(pool.close)
    pool.join()
    assert calls(run) == []


def test_a_joblib_loky_executor_made_before_the_run_is_refused(
    service: state.ProcessState, loky: Any, tmp_path: Path
) -> None:
    run = start_run(service)
    assert IN_A_RUN in refusal(joined(run), lambda: submit_write(loky, tmp_path / "run"))
    plain().run(submit_write, loky, tmp_path / "plain")
    assert [path.name for path in tmp_path.iterdir()] == ["plain"]


def test_a_loky_task_listed_under_background_real_runs_outside_any_request(
    service: state.ProcessState, loky: Any
) -> None:
    """Loky has queues of its own, with a feeder thread of their own."""
    run = start_run(service, background=ANY_PROCESS)
    assert outside().run(lambda: loky.submit(len, "abc").result(10)) == 3
    assert refused_calls(run) == []


def test_a_run_cannot_send_on_a_pools_own_queues(service: state.ProcessState, pool: Any) -> None:
    for send in (
        pool._inqueue._writer.send,
        pool._change_notifier.put,
        pool._change_notifier._writer.send,
    ):
        run = start_run(service)
        assert IN_A_RUN in refusal(joined(run), lambda send=send: send(None))


@pytest.mark.filterwarnings("ignore:unclosed running multiprocessing pool:ResourceWarning")
def test_a_pool_dropped_under_a_run_tears_itself_down_with_no_line(
    service: state.ProcessState,
) -> None:
    pools = [FORK.Pool(1)]
    [worker] = pools[0]._pool  # type: ignore[attr-defined]
    run = start_run(service)
    joined(run).run(lambda: (pools.clear(), gc.collect()))
    worker.join(10)
    assert not worker.is_alive()
    assert calls(run) == []


@pytest.mark.filterwarnings("always:unclosed running multiprocessing pool:ResourceWarning")
def test_a_send_a_team_hook_makes_inside_a_pools_teardown_is_still_decided(
    service: state.ProcessState, pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dropped pool warns while it stops its workers, and the team's hook runs inside that."""
    _receiver, sender = SPAWN.Pipe()
    refusals: list[str] = []

    def hook(*args: object, **options: object) -> None:
        for send in (sender.send, pool._outqueue._writer.send):
            refusals.append(refusal_here(lambda send=send: send(None)))

    monkeypatch.setattr(warnings, "showwarning", hook)
    pools = [FORK.Pool(1)]
    [worker] = pools[0]._pool  # type: ignore[attr-defined]
    joined(start_run(service)).run(lambda: (pools.clear(), gc.collect()))
    worker.join(10)
    assert not worker.is_alive()
    assert len(refusals) == 2
    assert all(IN_A_RUN in message for message in refusals)


# Threads of a pool that run the team's code


@pytest.mark.parametrize("hook", ["callback", "error_callback", "imap items"])
def test_a_thread_pools_callbacks_and_imap_items_follow_the_run_that_handed_them_over(
    service: state.ProcessState, tmp_path: Path, hook: str
) -> None:
    refusals: threads_queue.Queue[str] = threads_queue.Queue()

    def team_code(*_: object) -> None:
        refusals.put(refusal_here(lambda: start_shell(tmp_path / "written")))

    def items() -> Iterator[str]:
        team_code()
        yield "abc"

    run = start_run(service)
    with multiprocessing.pool.ThreadPool(1) as threads:
        use: Callable[[], object] = {
            "callback": lambda: threads.apply_async(len, ("abc",), callback=team_code),
            "error_callback": lambda: threads.apply_async(len, (1,), error_callback=team_code),
            "imap items": lambda: threads.imap(len, items()).next(10),
        }[hook]
        joined(run).run(use)
        assert "sh was started inside a test run" in refusals.get(timeout=10)
    assert not (tmp_path / "written").exists()


def test_a_process_pools_callback_outside_any_request_meets_the_outside_rules(
    service: state.ProcessState, pool: Any, tmp_path: Path
) -> None:
    """The task is listed. The program that its callback starts is not."""
    refusals: threads_queue.Queue[str] = threads_queue.Queue()

    def callback(_: object) -> None:
        refusals.put(refusal_here(lambda: start_shell(tmp_path / "written")))

    start_run(service, background=ANY_PROCESS)
    outside().run(lambda: pool.apply_async(os.getpid, callback=callback))
    assert OUTSIDE in refusals.get(timeout=10)
    assert not (tmp_path / "written").exists()


def test_a_done_callback_a_run_adds_follows_that_run_on_the_pools_manager_thread(
    service: state.ProcessState, executor: Any, tmp_path: Path
) -> None:
    refusals: threads_queue.Queue[str] = threads_queue.Queue()

    def callback(_: object) -> None:
        refusals.put(refusal_here(lambda: start_shell(tmp_path / "written")))

    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    future = plain().run(executor.submit, pipe.read_text)  # ends when something is written
    try:
        joined(start_run(service)).run(future.add_done_callback, callback)
    finally:
        pipe.write_text("end")
    assert "sh was started inside a test run" in refusals.get(timeout=10)
    assert not (tmp_path / "written").exists()


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_thread_pools_replacement_worker_is_never_the_pools_own(
    service: state.ProcessState, tmp_path: Path
) -> None:
    """The pool's own thread starts it, after another worker died."""
    with multiprocessing.pool.ThreadPool(1) as made:
        threads: Any = made
        [worker] = threads._pool
        threads.apply_async(sys.exit)  # ends the worker
        worker.join(10)
        threads._change_notifier.put(None)  # wakes the pool's own thread
        start_run(service)
        start = lambda: threads.apply_async(start_shell, (tmp_path / "written",)).get(10)  # noqa: E731
        assert OUTSIDE in refusal(outside(), start)
    assert not (tmp_path / "written").exists()


def test_a_thread_pool_used_and_closed_in_a_run_runs_and_stops(
    service: state.ProcessState,
) -> None:
    run = start_run(service)

    def use_threads() -> list[int]:
        with multiprocessing.pool.ThreadPool(1) as threads:
            lengths = threads.map(len, ["abc"])
            threads.close()
            threads.join()
        return lengths

    assert joined(run).run(use_threads) == [3]
    assert calls(run) == []


def test_only_a_process_pools_own_threads_count_as_its_own(service: state.ProcessState) -> None:
    """The gate does not decide what a pool's own threads send."""
    manager: Any = process._ExecutorManagerThread  # type: ignore[attr-defined]

    class TeamThread(manager):
        pass

    with state.internal_call():
        assert state.internal_thread(manager.__new__(manager))
        assert not state.internal_thread(TeamThread.__new__(TeamThread))
    pool_code = multiprocessing.pool.Pool._handle_tasks  # type: ignore[attr-defined]
    assert not state.internal_thread(threading.Thread(target=pool_code))

    with multiprocessing.pool.ThreadPool(1) as made:
        threads: Any = made
        own = {threads._worker_handler, threads._task_handler, *threads._pool}
        assert not own & set(state.INTERNAL)


class TeamContext:
    """A context of the team's that makes the pool's queue its own way."""

    def __init__(self, make_queue: Callable[[], object]) -> None:
        self.SimpleQueue = make_queue

    def __getattr__(self, name: str) -> Any:
        return getattr(SPAWN, name)


@pytest.mark.parametrize("shares", ["the queue", "its pipe"])
def test_a_teams_queue_used_as_a_thread_pools_notifier_is_never_the_pools_own(
    service: state.ProcessState, shares: str
) -> None:
    team_queue: Any = SPAWN.SimpleQueue()

    def make_queue() -> object:
        if shares == "the queue":
            return team_queue
        queue: Any = SPAWN.SimpleQueue()
        queue._reader, queue._writer = team_queue._reader, team_queue._writer
        queue._poll = team_queue._poll
        return queue

    class Threads(multiprocessing.pool.ThreadPool):
        def __init__(self) -> None:
            context: Any = TeamContext(make_queue)
            multiprocessing.pool.Pool.__init__(self, 1, context=context)

    threads = plain().run(Threads)
    try:
        for send in (team_queue.put, team_queue._writer.send):
            run = start_run(service)
            assert IN_A_RUN in refusal(joined(run), lambda send=send: send("from the run"))
    finally:
        plain().run(threads.terminate)


def test_closed_thread_pools_leave_no_open_files(service: state.ProcessState) -> None:
    """A service that makes a pool for each request would run out of them."""
    count = 40
    gc.collect()
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(count):
        with multiprocessing.pool.ThreadPool(1):
            pass
    gc.collect()
    assert len(os.listdir("/proc/self/fd")) - before < count


# The feeder thread of a queue, which sends what a put added to the queue's buffer


def add_to_buffer(queue: Any, item: object, wake_feeder: bool = True) -> None:
    """Add an item the way put does, but without calling put."""
    queue._sem.acquire()
    with queue._notempty:
        collections.deque.append(queue._buffer, item)
        if wake_feeder:
            queue._notempty.notify()


def send_on_pipe(queue: Any) -> None:
    """Send on the queue's pipe, past its put."""
    queue._writer.send_bytes(pickle.dumps("from the run"))


@pytest.mark.parametrize("make_queue", [SPAWN.Queue, lambda: LokyQueue(ctx=SPAWN)])
def test_an_item_a_run_adds_to_a_queues_buffer_is_never_sent(
    service: state.ProcessState, make_queue: Callable[[], Any]
) -> None:
    queue = make_queue()
    start_feeder(queue)
    run = start_run(service)
    joined(run).run(add_to_buffer, queue, "from the run")
    plain().run(queue.put, "from a plain request")
    assert queue.get(timeout=10) == "from a plain request"
    [line] = calls(run)
    assert line["call"] == "process:multiprocessing"
    assert line["action"] == "refused"
    assert "background_entry" not in line  # no entry would let it through
    queue.close()
    queue.join_thread()


def test_every_run_open_when_a_feeder_refuses_an_item_gets_the_refusal(
    service: state.ProcessState, queue: Any
) -> None:
    runs = [start_run(service, name=f"run-0123456789a{number}") for number in range(2)]
    joined(runs[0]).run(add_to_buffer, queue, "from the run")
    eventually(lambda: all(refused_calls(run) == ["process:multiprocessing"] for run in runs))


def test_an_item_a_run_left_in_a_queues_buffer_is_refused_after_the_run_closed(
    service: state.ProcessState, queue: Any, capfd: pytest.CaptureFixture[str]
) -> None:
    run = start_run(service)
    joined(run).run(lambda: add_to_buffer(queue, "from the run", wake_feeder=False))
    service.unregister(run)
    plain().run(queue.put, "from a plain request")
    assert queue.get(timeout=10) == "from a plain request"
    assert f"scrimmage: {process_gate.UNFED}" in capfd.readouterr().err


def test_an_item_whose_put_failed_is_no_decided_item(service: state.ProcessState) -> None:
    queue: Any = SPAWN.Queue(maxsize=1)
    item = ["did not fit"]
    plain().run(queue.put, "first")
    with pytest.raises(threads_queue.Full):
        plain().run(queue.put, item, block=False)
    assert queue.get(timeout=10) == "first"

    run = start_run(service)
    joined(run).run(add_to_buffer, queue, item)
    eventually(lambda: refused_calls(run) == ["process:multiprocessing"])
    assert not queue._reader.poll()
    queue.close()
    queue.join_thread()


def test_a_feeder_whose_check_was_taken_away_has_no_send_of_its_own(
    service: state.ProcessState, queue: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(multiprocessing.queues, "_ForkingPickler", ForkingPickler)
    run = start_run(service)
    joined(run).run(add_to_buffer, queue, "from the run")
    eventually(lambda: refused_calls(run) == ["process:multiprocessing"])
    assert not queue._reader.poll()


def test_a_runs_send_on_a_queues_pipe_is_refused_whatever_its_feeder_dropped(
    service: state.ProcessState, queue: Any
) -> None:
    plain().run(queue.put, lambda: None)  # cannot be pickled, so the feeder drops it
    plain().run(queue.put, "from a plain request")
    assert queue.get(timeout=10) == "from a plain request"
    run = start_run(service)
    assert IN_A_RUN in refusal(joined(run), lambda: send_on_pipe(queue))
    assert not queue._reader.poll()


class CallsWhenPickled:
    """An item of the team's that calls a function while it is pickled."""

    def __init__(self, function: Callable[[], object]) -> None:
        self.function = function

    def __reduce__(self) -> tuple[type, tuple[str]]:
        self.function()
        return str, ("pickled",)


def test_a_send_made_while_a_decided_item_is_pickled_is_refused(
    service: state.ProcessState, queue: Any
) -> None:
    refusals: list[str] = []
    item = CallsWhenPickled(lambda: refusals.append(refusal_here(lambda: send_on_pipe(queue))))
    run = start_run(service)
    plain().run(queue.put, item)
    assert queue.get(timeout=10) == "pickled"
    assert OUTSIDE in refusals[0]
    assert refused_calls(run) == ["process:multiprocessing"]


def test_a_send_a_queues_error_hook_makes_after_a_failed_pickle_is_refused(
    service: state.ProcessState,
) -> None:
    refusals: list[str] = []

    class TeamQueue(multiprocessing.queues.Queue):  # type: ignore[type-arg]
        def _on_queue_feeder_error(self, e: Exception, obj: object) -> None:
            refusals.append(refusal_here(lambda: send_on_pipe(self)))

    queue = TeamQueue(ctx=SPAWN)
    start_feeder(queue)
    start_run(service)
    plain().run(queue.put, lambda: None)  # cannot be pickled
    plain().run(queue.put, "from a plain request")
    assert queue.get(timeout=10) == "from a plain request"
    assert OUTSIDE in refusals[0]
    queue.close()
    queue.join_thread()


def test_a_runs_send_while_a_decided_item_is_pickled_is_refused(
    service: state.ProcessState, queue: Any
) -> None:
    pickling, finish = threading.Event(), threading.Event()

    def wait() -> None:
        pickling.set()
        finish.wait(10)

    plain().run(queue.put, CallsWhenPickled(wait))
    assert pickling.wait(10)
    run = start_run(service)
    assert IN_A_RUN in refusal(joined(run), lambda: send_on_pipe(queue))
    finish.set()
    assert queue.get(timeout=10) == "pickled"


def test_a_program_started_while_an_item_is_pickled(
    service: state.ProcessState, queue: Any, tmp_path: Path
) -> None:
    """A SimpleQueue pickles inside its put, which background_real lists, so the start passes.
    That is a known limit. A Queue pickles on its feeder thread, where the start is refused."""
    target = tmp_path / "written"
    item = CallsWhenPickled(lambda: start_shell(target))
    simple = SPAWN.SimpleQueue()

    run = start_run(service)
    assert IN_A_RUN in refusal(joined(run), lambda: simple.put(item))
    assert not target.exists()
    service.unregister(run)

    listed = start_run(service, background=ANY_PROCESS)
    outside().run(simple.put, item)
    assert target.exists()
    target.unlink()

    outside().run(queue.put, item)
    eventually(lambda: refused_calls(listed) == ["process:sh"])
    assert not target.exists()


def test_a_feeders_pickled_bytes_pass_only_on_its_own_pipe(
    service: state.ProcessState, queue: Any
) -> None:
    other: Any = SPAWN.Queue()
    pickled = pickle.dumps("decided")
    refusals: list[str] = []

    def feeder() -> None:
        state.FEEDERS[threading.current_thread()] = queue._writer
        for pipe in (other._writer, queue._writer):
            process_gate._fed.sent = (queue._writer, pickled)  # what the check leaves
            refusals.append(refusal_here(lambda pipe=pipe: pipe.send_bytes(pickled)))

    thread = threading.Thread(target=feeder)
    joined(start_run(service)).run(thread.start)
    thread.join(10)
    assert IN_A_RUN in refusals[0]
    assert refusals[1] == "not refused"
    assert not other._reader.poll()
    assert queue._reader.recv() == "decided"


def test_a_feeder_is_registered_only_as_its_queues_own_put_starts_it(
    service: state.ProcessState, queue: Any
) -> None:
    assert state.FEEDERS[queue._thread] is queue._writer

    started_by_a_run: Any = SPAWN.Queue()
    joined(start_run(service)).run(started_by_a_run._start_thread)
    assert started_by_a_run._thread not in state.FEEDERS
    started_by_a_run.close()
    started_by_a_run.join_thread()

    arguments = (queue._buffer, queue._notempty, queue._send_bytes)
    copy = threading.Thread(target=type(queue)._feed, args=arguments)
    with state.internal_call():
        state.note_feeder(copy)
    assert copy not in state.FEEDERS


# Python's resource tracker, and uvicorn's workers


@pytest.mark.parametrize("method", ["spawn", "forkserver"])
def test_the_shared_tracker_started_with_the_service_lets_a_run_make_a_lock_with_no_start(
    service: state.ProcessState, method: str
) -> None:
    context = multiprocessing.get_context(method)
    run = start_run(service)
    joined(run).run(lambda: (context.Lock(), context.Queue(), context.SimpleQueue()))
    assert calls(run) == []


def test_a_tracker_start_or_relaunch_under_a_run_or_outside_is_decided(
    service: state.ProcessState,
) -> None:
    tracker: Any = resource_tracker.ResourceTracker()
    python = os.path.basename(sys.executable)
    run = start_run(service)
    assert f'Add "process:{python}"' in refusal(joined(run), tracker.ensure_running)
    assert OUTSIDE in refusal(outside(), tracker.ensure_running)
    assert tracker._pid is None


def test_uvicorns_supervisor_starts_the_tracker_before_it_runs_its_workers(
    service: state.ProcessState, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    monkeypatch.setattr(process_gate, "start_tracker", lambda: order.append("tracker"))

    class Multiprocess:
        def run(self) -> None:
            order.append("workers")

    class Process:
        def always_pong(self) -> None: ...

    supervisors: Any = types.SimpleNamespace(Multiprocess=Multiprocess, Process=Process)
    process_gate.patch_uvicorn_worker(supervisors)
    Multiprocess().run()
    assert order == ["tracker", "workers"]


def test_a_uvicorn_without_always_pong_stops_the_service_naming_why(
    service: state.ProcessState,
) -> None:
    messages: list[str] = []
    service.stop = messages.append
    supervisors: Any = types.SimpleNamespace(Process=object)
    process_gate.patch_uvicorn_worker(supervisors)
    assert "always_pong" in messages[0]


def test_a_server_method_a_runs_code_calls_is_the_runs_own_call(
    service: state.ProcessState,
) -> None:
    """Uvicorn's always_pong counts as already decided, but not when a run calls it."""
    decided: list[bool] = []

    class Worker:
        def pong(self) -> None:
            decided.append(state.in_decided_call())
            raise StopIteration  # always_pong never ends by itself

    worker: Any = Worker()
    for context in (joined(start_run(service)), outside()):
        with pytest.raises(StopIteration):
            context.run(UvicornWorker.always_pong, worker)
    assert decided == [False, True]


# Subinterpreters, which have no Scrimmage in them


def new_interpreter() -> Any:
    from concurrent import interpreters  # type: ignore[attr-defined]

    return interpreters.create()  # type: ignore[attr-defined]


@needs_interpreters
def test_an_interpreter_pool_executor_submit_in_a_run_is_refused(
    service: state.ProcessState,
) -> None:
    from concurrent.futures import InterpreterPoolExecutor  # type: ignore[attr-defined]

    with InterpreterPoolExecutor(max_workers=1) as pool:
        for submit in (pool.submit, lambda *task: ThreadPoolExecutor.submit(pool, *task)):
            run = start_run(service)
            assert IN_A_RUN in refusal(joined(run), lambda submit=submit: submit(len, "abc"))
        assert plain().run(lambda: pool.submit(len, "abc").result(10)) == 3


@needs_interpreters
def test_interpreter_exec_in_a_run_is_refused(service: state.ProcessState, tmp_path: Path) -> None:
    target = tmp_path / "written"
    code = f"open({str(target)!r}, 'w').close()"
    interpreter = new_interpreter()
    assert IN_A_RUN in refusal(joined(start_run(service)), lambda: interpreter.exec(code))
    assert not target.exists()
    interpreter.close()


@needs_interpreters
def test_interpreter_call_in_a_run_is_refused(service: state.ProcessState) -> None:
    interpreter = new_interpreter()
    assert IN_A_RUN in refusal(joined(start_run(service)), lambda: interpreter.call(len, "abc"))
    interpreter.close()


@needs_interpreters
def test_interpreter_call_in_thread_in_a_run_is_refused(service: state.ProcessState) -> None:
    interpreter = new_interpreter()
    call = lambda: interpreter.call_in_thread(len, "abc").join()  # noqa: E731
    assert IN_A_RUN in refusal(joined(start_run(service)), call)
    interpreter.close()


@needs_interpreters
def test_a_put_on_a_subinterpreters_queue_in_a_run_is_refused(
    service: state.ProcessState,
) -> None:
    from concurrent import interpreters  # type: ignore[attr-defined]

    queue = interpreters.create_queue()  # type: ignore[attr-defined]
    for put in (queue.put, queue.put_nowait):
        run = start_run(service)
        assert IN_A_RUN in refusal(joined(run), lambda put=put: put("from the run"))
    assert queue.empty()
