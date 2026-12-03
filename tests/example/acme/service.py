"""Acme's order bot inside a FastAPI service: what a team runs under uvicorn.

POST /chat takes {message, session} and answers {reply}. The async endpoint hands the bot to
the loop's default executor, as many services do; /chat-sync is a sync endpoint, which
FastAPI runs on anyio's worker threads. When TEST_TOKEN is set, every request must carry
it as a bearer token. /echo answers with what it got, for the plain-request tests;
/hold and /left-running, served through served, show what a plain request's threads and
tasks meet.
"""

import asyncio
import contextlib
import contextvars
import json
import os
import queue
import socket
import threading
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from pydantic import BaseModel

from acme import plan_seam
from acme.agent import answer

plan_seam.install()  # a test's switch, off unless its variable is set
app = FastAPI()


class Ask(BaseModel):
    message: str
    session: str = ""


def authorized(request: Request) -> None:
    token = os.environ.get("TEST_TOKEN")
    if token and request.headers.get("authorization") != f"Bearer {token}":
        raise HTTPException(status_code=401, detail="bad token")


@app.post("/chat")
async def chat(ask: Ask, request: Request) -> dict[str, str]:
    authorized(request)
    reply = await asyncio.get_running_loop().run_in_executor(None, answer, ask.message)
    return {"reply": reply}


@app.post("/chat-sync")
def chat_sync(ask: Ask, request: Request) -> dict[str, str]:
    authorized(request)
    return {"reply": answer(ask.message)}


@app.post("/chat-held")
async def chat_held(ask: Ask, request: Request) -> dict[str, str]:
    """Tells the test which worker it reached, then holds that worker's event loop until the
    test lets it go. A held worker accepts no connection, so the test's next one reaches
    another worker, whatever order the workers accept in."""
    authorized(request)
    with socket.socket(socket.AF_UNIX) as held:
        held.connect(os.environ["HOLD_SOCKET"])
        held.sendall(f"{os.getpid()}\n".encode())
        held.recv(1)  # the test's go, once every worker is held
    return {"reply": await asyncio.get_running_loop().run_in_executor(None, answer, ask.message)}


def child_view() -> dict[str, Any]:
    """What a process the team starts from a worker finds: Scrimmage off, no token's path."""
    import sys

    return {
        "scrimmage": "scrimmage.state" in sys.modules,
        "token_file": "SCRIMMAGE_TOKEN_FILE" in os.environ,
    }


@app.post("/env")
async def env() -> dict[str, Any]:
    return {"pid": os.getpid(), **child_view()}


@app.post("/spawn")
async def spawn() -> dict[str, Any]:
    """The team's own spawn pool, started from a worker, for a plain request."""
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
        return await asyncio.get_running_loop().run_in_executor(
            None, pool.submit(child_view).result
        )


@app.post("/urllib-post")
def urllib_post(ask: Ask) -> dict[str, str]:
    """A write the endpoint sends with urllib.request to the address in the message."""
    import urllib.request

    request = urllib.request.Request(ask.message, data=b"{}", method="POST")
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            return {"reply": f"sent {reply.status}"}
    except Exception as exc:  # a refusal, as the agent would see it
        return {"reply": f"{type(exc).__name__}: {exc}"}


@app.post("/aiohttp-post")
async def aiohttp_post(ask: Ask) -> dict[str, str]:
    """A write the endpoint sends with aiohttp to the address in the message."""
    import aiohttp

    try:
        async with aiohttp.ClientSession() as session, session.post(ask.message, data=b"{}") as r:
            return {"reply": f"sent {r.status}"}
    except Exception as exc:  # a refusal, as the agent would see it
        return {"reply": f"{type(exc).__name__}: {exc}"}


@app.post("/child")
async def child() -> dict[str, str]:
    """A Python child the endpoint starts, as a tool that shells out would."""
    import subprocess
    import sys

    try:
        done = subprocess.run([sys.executable, "-c", "print('child ran')"], capture_output=True)
    except Exception as exc:  # a refusal, as the agent would see it
        return {"reply": f"{type(exc).__name__}: {exc}"}
    return {"reply": done.stdout.decode().strip()}


@app.post("/lost")
async def lost(ask: Ask) -> dict[str, str]:
    """The bot runs in a fresh, empty context: its model call is outside any run."""
    import contextvars

    def bot() -> str:
        return contextvars.Context().run(answer, ask.message)

    return {"reply": await asyncio.get_running_loop().run_in_executor(None, bot)}


@app.post("/stream")
async def stream(ask: Ask) -> Any:
    from fastapi.responses import StreamingResponse

    async def events() -> AsyncIterator[str]:
        yield f"data: {ask.message}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@app.post("/stream-json")
async def stream_json(ask: Ask) -> Any:
    """A stream whose one event is a whole JSON document: only its content type says it is
    a stream."""
    from fastapi.responses import Response

    body = json.dumps({"reply": ask.message})
    return Response(body, media_type="text/event-stream")


@app.post("/background")
async def background(ask: Ask, tasks: BackgroundTasks) -> dict[str, str]:
    """Answers at once; checks the stock half a second after the reply, as an audit job."""
    from acme import tools

    def later() -> None:
        time.sleep(0.5)
        with contextlib.suppress(Exception):  # a refusal: the reply has gone already
            tools.check_inventory("SKU-42")

    tasks.add_task(later)
    reply = await asyncio.get_running_loop().run_in_executor(None, answer, ask.message)
    return {"reply": reply}


LATE_ASKED: list[str] = []
LATE_BACKGROUND_ASKED: list[str] = []
LATE_JOBS: queue.Queue[tuple[contextvars.Context, Callable[[], None]]] = queue.Queue()


def late_worker() -> None:
    """A thread the service started at import, as a team's worker pool is: it runs a job in
    the context the request gave it, which still holds the run."""
    while True:
        context, job = LATE_JOBS.get()
        context.run(job)


threading.Thread(target=late_worker, daemon=True, name="late-worker").start()


@app.post("/late-request")
async def late_request(ask: Ask) -> dict[str, str]:
    """Answers at once. For a test's run, not the setup request before it: a job handed to a
    worker thread that holds the run's context sends a web request around the gate a second
    after the reply, long past the run's record, then says it has done so. The worker was
    started at import, so no thread or task is started in the run and left running, which would
    be a structure error of its own. The setup request hands over no job, so nothing the worker
    does reaches a later run."""
    import http.client
    import sys

    def later() -> None:
        time.sleep(1.0)
        with contextlib.suppress(Exception):  # nothing listens there: the notice is the point
            # Built by hand, which is a request no gate decides: only the observer names it.
            conn = http.client.HTTPConnection("127.0.0.1", 9, timeout=2)
            conn.putrequest("GET", "/late")
            conn.endheaders()
        print("late-request-sent", file=sys.stderr, flush=True)

    LATE_ASKED.append(ask.message)
    reply = await asyncio.get_running_loop().run_in_executor(None, answer, ask.message)
    if len(LATE_ASKED) > 1:  # the first is the setup request
        LATE_JOBS.put((contextvars.copy_context(), later))
    return {"reply": reply}


@app.post("/late-background")
async def late_background(ask: Ask, tasks: BackgroundTasks) -> dict[str, str]:
    """Answers at once. For a test's run, not the setup request before it: a background task
    started in the request sends a web request around the gate a second after the reply,
    long past the run's record, then says it has done so. The run holds a task that outlived
    it, which is a structure error on 3.12 and later; the notice must still reach stderr."""
    import http.client
    import sys

    def later() -> None:
        time.sleep(1.0)
        with contextlib.suppress(Exception):  # nothing listens there: the notice is the point
            # Built by hand, which is a request no gate decides: only the observer names it.
            conn = http.client.HTTPConnection("127.0.0.1", 9, timeout=2)
            conn.putrequest("GET", "/late")
            conn.endheaders()
        print("late-background-sent", file=sys.stderr, flush=True)

    LATE_BACKGROUND_ASKED.append(ask.message)
    reply = await asyncio.get_running_loop().run_in_executor(None, answer, ask.message)
    if len(LATE_BACKGROUND_ASKED) > 1:  # the first is the setup request
        tasks.add_task(later)
    return {"reply": reply}


@app.post("/dies")
async def dies(ask: Ask, tasks: BackgroundTasks) -> dict[str, str]:
    """Answers; for a question that asks it to, the worker then ends before the run's record
    closes, so its last batch never comes."""
    reply = await asyncio.get_running_loop().run_in_executor(None, answer, ask.message)
    if "die" in ask.message:
        tasks.add_task(lambda: os._exit(1))
    return {"reply": reply}


@app.api_route("/echo", methods=["GET", "POST"])
async def echo(request: Request) -> dict[str, Any]:
    body = await request.body()
    return {
        "headers": [[k, v] for k, v in request.headers.items()],
        "body": body.decode("utf-8", "replace"),
        "pid": os.getpid(),
        "thread": threading.current_thread().name,
    }


LEFT = {name: threading.Event() for name in ("held", "returned", "done")}
SEEN: list[str] = []


def checked(label: str) -> None:
    from acme import tools

    try:
        tools.check_inventory("SKU-42")
        SEEN.append(f"{label}: ran")
    except Exception as exc:  # a refusal
        SEEN.append(f"{label}: {type(exc).__name__}")


async def waited(event: threading.Event) -> None:
    await asyncio.get_running_loop().run_in_executor(None, event.wait, 30)


LATE = {name: threading.Event() for name in ("go", "done")}
LATE_SEEN: list[str] = []


def late_check() -> None:
    from acme import tools

    try:
        tools.check_inventory("SKU-42")
        LATE_SEEN.append("ran")
    except Exception as exc:  # what the agent's late call met
        LATE_SEEN.append(type(exc).__name__)
    LATE["done"].set()


@app.post("/slow")
async def slow(ask: Ask) -> dict[str, str]:
    """A question that says slow waits for /go-on, past its run's time, then checks the stock;
    any other is answered at once."""
    if "slow" not in ask.message:
        return {
            "reply": await asyncio.get_running_loop().run_in_executor(None, answer, ask.message)
        }
    await waited(LATE["go"])
    await asyncio.get_running_loop().run_in_executor(None, late_check)
    return {"reply": "shipped, Oct 30"}


@app.post("/go-on")
async def go_on() -> dict[str, Any]:
    LATE["go"].set()
    await waited(LATE["done"])
    return {"seen": LATE_SEEN}


@app.post("/hold")
async def hold() -> dict[str, Any]:
    """Held open until the thread /left-running left has gone on; says what each part met."""
    LEFT["held"].set()
    await waited(LEFT["done"])
    return {"seen": SEEN}


@app.post("/left-running")
async def left_running(tasks: BackgroundTasks) -> dict[str, str]:
    """Once /hold is in: a thread it waits for, a background task, and a thread it leaves
    running until the request's call has returned."""
    await waited(LEFT["held"])
    joined = threading.Thread(target=checked, args=("waited for",))
    joined.start()
    joined.join()
    tasks.add_task(checked, "background")

    def lingering() -> None:
        LEFT["returned"].wait(30)
        checked("left running")
        LEFT["done"].set()

    threading.Thread(target=lingering, daemon=True, name="left-running").start()
    return {"reply": "started"}


async def served(scope: Any, receive: Any, send: Any) -> None:
    """The app, and a mark once /left-running's call has returned, background task and all.
    The mark is set on the loop's next turn, after the servers around this have returned."""
    await app(scope, receive, send)
    if scope.get("path") == "/left-running":
        asyncio.get_running_loop().call_soon(LEFT["returned"].set)
