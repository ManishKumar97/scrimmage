# pyright: standard, reportPrivateUsage=true
"""The gate at aiohttp's middleware point, inside the session's redirect loop.

aiohttp runs the client's middlewares once for every request it sends: each redirect hop, and
each retry of a dropped connection. The gate adds one middleware to the call, after the ones
the program gave, so what is decided is what would be sent. It sits below aiohttp's redirects
and above its connection: a mock or a refusal opens no socket, an injected fault is raised
where the real failure is, and a real call goes on untouched. The decision is the web rule
every client shares: a GET or a HEAD runs, anything else is refused unless the test lists it or
mocks it. The SDK never imports aiohttp: the hook patches it when the agent imports it.

The gate reads these private names of aiohttp, and none of them is public API: the session's
_request, which is wrapped to pass the middleware, and its _middlewares and _auto_decompress;
the request's _body, _traces and _session; BytesPayload._value; and StreamReader.unread_data.
The tests run each of them against the oldest and the newest aiohttp that is tested.
"""

import errno
import inspect
import os
import socket
import sys
import threading
import types
import warnings
from collections.abc import Awaitable, Callable, Mapping, Sequence
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

from scrimmage import changes, delay, hooks, ungated
from scrimmage.changes import Changed, Unchangeable
from scrimmage.config import CONNECTION, Fault, slow_seconds
from scrimmage.http_gate import (
    GATED,
    WEB_CAP,
    Bound,
    Context,
    RequestView,
    chained,
    left_as_it_is,
    params,
    prepare_view,
    reason_phrase,
    record_web,
    refuse,
    settle_reply,
    version,
)
from scrimmage.labels import matches_real
from scrimmage.state import Step, blob, error_text
from scrimmage.urllib3_gate import bare_host, mock_reply, web_answer

# The minor versions this release was tested with. Middlewares, which the gate is built on,
# came with 3.12, so an older aiohttp cannot be gated and stops the program.
TESTED = {"aiohttp": ((3, 12), (3, 14))}
CHUNK = 64 * 1024
MISSING: Any = object()
# What a built reply's stream may hold before it would ask its protocol to pause.
LIMIT = 2**16
# The names of the stream's reads that hand the caller bytes, and how to find the bytes in
# what each returns.
READS = ("read", "readany", "readchunk", "readexactly", "readline", "readuntil")
NAMES = (
    "ClientSession",
    "ClientTimeout",
    "ClientOSError",
    "ClientConnectorError",
    "ClientProxyConnectionError",
    "SocketTimeoutError",
    "HttpVersion11",
)


def gatable(module: ModuleType) -> bool:
    """The function the gate wraps takes the middlewares by name, and what faults and mocks are
    built from is there."""
    found = version(module)
    if found is not None and found < TESTED["aiohttp"][0]:
        return False
    send = getattr(getattr(module, "ClientSession", None), "_request", None)
    try:
        given = inspect.signature(send).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    wanted = given.get("middlewares")
    if wanted is None or wanted.kind is not inspect.Parameter.KEYWORD_ONLY:
        return False
    return all(hasattr(module, name) for name in NAMES) and hasattr(module, "streams")


def install(ctx: Context) -> None:
    hooks.on_import("aiohttp", lambda module: patch(module, ctx))


def patch(module: ModuleType, ctx: Context) -> None:
    cls = getattr(module, "ClientSession", None)
    original: Any = getattr(cls, "_request", None)
    if getattr(original, GATED, False):
        return
    if not gatable(module):
        # Importing aiohttp sends nothing, and a library such as botocore imports it without
        # using it. The program is stopped when a request is sent through it, not before.
        message = (
            f"aiohttp {getattr(module, '__version__', '?')} does not have the functions "
            "Scrimmage gates, so its calls cannot be checked, and the program is stopped; "
            "the gate needs the middlewares of aiohttp 3.12 or newer"
        )

        async def stops(self: Any, *args: Any, **kwargs: Any) -> Any:
            ctx.process.structure("aiohttp", message, ctx.stop)
            return await original(self, *args, **kwargs)

        setattr(stops, GATED, True)
        cls._request = stops  # type: ignore[union-attr]
        return
    ctx.process.newer_version("aiohttp", version(module), TESTED["aiohttp"])

    async def request(self: Any, method: Any, str_or_url: Any, **kwargs: Any) -> Any:
        # A call's own middlewares replace the session's, so the session's are the default.
        given = kwargs.get("middlewares")
        if given is None:
            given = getattr(self, "_middlewares", None) or ()
        kwargs["middlewares"] = (*given, deciding(ctx, module, self, kwargs))
        return await original(self, method, str_or_url, **kwargs)

    setattr(request, GATED, True)
    cls._request = request  # type: ignore[union-attr]


def deciding(
    ctx: Context, module: ModuleType, session: Any, called: dict[str, Any]
) -> Callable[[Any, Any], Awaitable[Any]]:
    """The middleware for one call: it decides each request aiohttp is about to send."""
    total, sock_read = timeouts_of(module, session, called)
    auto = called.get("auto_decompress")
    if auto is None:
        auto = getattr(session, "_auto_decompress", True)

    async def gate(req: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        view = view_of(req)
        # A gate above, such as httpx's, decided this very request. A WebSocket upgrade is
        # decided again, as one, because that gate saw a plain GET.
        if ungated.covered(view) and not upgrades(view):
            return await handler(req)
        task = sys.modules["asyncio"].current_task()
        prepared = prepare_view(ctx, view, f"task-{id(task)}", unbudgeted=ungated.library_of)
        if prepared is None:
            return await handler(req)
        bound, step, extra = prepared
        named = another_host(req)
        if named is not None:
            bound.run.refuse(step, "unsupported_request")
            refuse(
                bound.run,
                step,
                f"{view.method} {view.raw_path} is sent to {view.host} but its Host header "
                f"names {named}, so what the test decided is not what the server would see; "
                "send it to the host it is for",
            )
        change = None
        mode = step.decision.action
        if step.decision.under is not None:  # a carried fault: the call goes as the baseline's
            mode = step.decision.under
            change = await slowed(bound, module, step, total, sock_read)
        if upgrades(view) and mode != "fault":
            held_for = refused_upgrade(bound, step, view, mode)
            if held_for is not None:
                bound.run.refuse(step, "unsupported_request")
                refuse(bound.run, step, held_for)
        if mode == "fault":
            return await fault(bound, module, step, view, extra, req, total, sock_read)
        if mode == "mock":
            made = mock_reply(bound, step, view, extra, change)
            return await response_of(module, req, made)
        try:
            response = await handler(req)
        except BaseException as exc:
            bound.run.finish(step, error=exc)
            raise
        if change is not None:
            return await changed(bound, module, step, view, extra, req, response, change, auto)
        return watch(bound, step, view, extra, response)

    return gate


def upgrades(view: RequestView) -> bool:
    """A request for a WebSocket, which ws_connect sends as a GET."""
    return view.headers.get("upgrade", "").lower() == "websocket"


def refused_upgrade(bound: Bound, step: Step, view: RequestView, mode: str) -> str | None:
    """Why a WebSocket upgrade does not go on, or None. What is sent on it afterwards is not
    seen, so it runs only when the test lists it, and no mock can answer it."""
    where = f"{view.method} {view.raw_path} to {view.host} upgrades to a WebSocket"
    if mode == "mock":
        return (
            f"{where}, and a mock cannot answer an upgrade, as it has no connection to speak "
            "on; list it under [agent] real to run it for real"
        )
    call = step.call
    plan = bound.run.plan
    if matches_real(list(plan.real), call.label, call.method, call.name) or call.short in plan.real:
        return None
    return (
        f"{where}, and what is sent on it afterwards is not decided or recorded, so it runs "
        f'only when the test lists it; add "{call.label} {call.method} {call.name}" to real if it '
        "is safe to run for real"
    )


def timeouts_of(module: ModuleType, session: Any, called: dict[str, Any]) -> tuple[Any, Any]:
    """The total and the socket read timeout this call runs under: its own, else the session's.
    aiohttp reads 0 as no timeout, so 0 is given back as None."""
    given: Any = called.get("timeout", MISSING)
    if given is MISSING:
        given = getattr(session, "timeout", None)
    kind: Any = module.ClientTimeout
    found: Any = given if isinstance(given, kind) else kind(total=given)  # a number or None
    return found.total or None, found.sock_read or None


def another_host(req: Any) -> str | None:
    """The host a Host header names when it is not the host the socket goes to."""
    value = req.headers.get("Host")
    if not value:
        return None
    try:
        named = urlsplit("//" + str(value)).hostname
    except ValueError:
        return str(value)
    if named is None or bare_host(named) == bare_host(req.url.raw_host):
        return None
    return named


def view_of(req: Any) -> RequestView:
    """The request as the gate decides it, for this hop: the target host, not a proxy's."""
    url = req.url
    body: Any = getattr(req, "_body", None)
    bytes_payload = getattr(sys.modules.get("aiohttp.payload"), "BytesPayload", ())
    held = bytes(body._value) if isinstance(body, bytes_payload) else None
    return RequestView(
        method=str(req.method).upper(),
        scheme=url.scheme,
        host=str(url.raw_host or "").lower().rstrip("."),
        port=url.port,
        path=url.path,
        raw_path=url.raw_path,
        query=url.raw_query_string.encode(),
        body=held,
        headers={str(k).lower(): str(v) for k, v in req.headers.items()},
    )


def read_timed_out(module: ModuleType, total: Any, sock_read: Any) -> Exception:
    """The error for a server that did not answer, from the timeout that ends first. The total
    timeout cancels the task, and its error is raised from that."""
    if sock_read is not None and (total is None or sock_read <= total):
        return module.SocketTimeoutError("Timeout on reading data from socket")
    cancelled = sys.modules["asyncio"].CancelledError()
    return chained(TimeoutError(), cause=cancelled, context=cancelled)


def address_of(host: str, port: int | None) -> str:
    """The address asyncio names in a failed connect, as its tuple prints."""
    return str((host, port, 0, 0) if ":" in host else (host, port))


def connection_failure(module: ModuleType, req: Any, word: str) -> Exception:
    """aiohttp's error for a connection that failed, chained as a real one is."""
    key = req.connection_key
    proxy = req.proxy
    host, port = str(req.url.raw_host), req.url.port
    if proxy is not None and word != "reset":  # the connection that failed is the proxy's
        host, port = str(proxy.raw_host), proxy.port
        key = key._replace(
            host=host,
            port=port,
            is_ssl=proxy.scheme == "https",
            proxy=None,
            proxy_auth=None,
            proxy_headers_hash=None,
        )
    if word == "dns":
        below = socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        kind = getattr(module, "ClientConnectorDNSError", module.ClientConnectorError)
        return chained(kind(key, below), below, below)
    if word == "refused":
        refused = ConnectionRefusedError(
            errno.ECONNREFUSED, f"Connect call failed {address_of(host, port)}"
        )
        kind = (
            module.ClientProxyConnectionError if proxy is not None else module.ClientConnectorError
        )
        return chained(kind(key, refused), refused, refused)
    reset = ConnectionResetError(errno.ECONNRESET, os.strerror(errno.ECONNRESET))
    # Raised from the protocol's callback, outside any except, so nothing is its context.
    return chained(module.ClientOSError(reset.errno, reset.strerror), reset, None)


async def fault(
    ctx: Bound,
    module: ModuleType,
    step: Step,
    view: RequestView,
    extra: dict[str, object],
    req: Any,
    total: Any,
    sock_read: Any,
) -> Any:
    """Raise what a real outage raises, or build the reply a fault is. Nothing is sent."""
    planned = ctx.run.plan.faults[step.decision.fault or 0]
    if planned.do == "timeout":
        ctx.run.fail(step, read_timed_out(module, total, sock_read))
    if planned.do in CONNECTION:
        ctx.run.fail(step, connection_failure(module, req, planned.do))
    made = settle_reply(ctx, step, view.method, extra, web_answer(planned))
    return await response_of(module, req, made)


async def slowed(
    ctx: Bound, module: ModuleType, step: Step, total: Any, sock_read: Any
) -> Fault | None:
    """Under a carried fault, before the request is sent: wait if the fault is slow. Returns
    the fault if it changes the reply. A wait cut short ends the call, with its line."""
    planned = ctx.run.plan.faults[step.decision.fault or 0]
    seconds = slow_seconds(planned.do)
    if seconds is None:
        return planned
    limits = [x for x in (sock_read, total) if x is not None]
    try:
        await delay.wait_steps(
            ctx.run,
            step,
            seconds,
            sys.modules["asyncio"].sleep,
            read_timeout=min(limits) if limits else None,
            timed_out=lambda: read_timed_out(module, total, sock_read),
        )
    except BaseException as exc:
        ctx.run.finish(step, error=exc)
        raise
    return None


class Flow:
    """What a built reply's stream asks of its protocol. Nothing reads from a socket here, so
    there is nothing to pause."""

    _reading_paused = False

    def pause_reading(self) -> None:
        pass

    def resume_reading(self, *args: object, **kwargs: object) -> None:
        pass


class Held:
    """The connection a built reply is given. It holds nothing: it only runs what the session
    asked to be told when the reply is let go."""

    def __init__(self, message: Any, stream: Any) -> None:
        self.protocol = self
        self.upgraded = False
        self.message, self.stream = message, stream
        self.callbacks: list[Callable[[], None]] = []

    async def read(self) -> tuple[Any, Any]:
        return self.message, self.stream

    def add_callback(self, callback: Callable[[], None]) -> None:
        self.callbacks.append(callback)

    def release(self) -> None:
        calls, self.callbacks = self.callbacks, []
        for callback in calls:
            callback()

    close = release


async def response_of(
    module: ModuleType,
    req: Any,
    answer: tuple[int, Mapping[str, str] | Sequence[tuple[str, str]], bytes],
    phrase: str | None = None,
) -> Any:
    """An aiohttp reply over bytes, started as aiohttp starts a real one, so its version's own
    handling of headers and cookies applies. The stream is fed whole and left unread, so
    read(), iter_chunked and the rest work on it. It holds no connection."""
    status, headers, body = answer
    pairs = list(headers.items()) if isinstance(headers, Mapping) else list(headers)
    multidict = sys.modules["multidict"]
    stream = sys.modules["aiohttp.streams"].StreamReader(
        Flow(), max(len(body) + 1, LIMIT), loop=req.loop
    )
    if body:
        stream.feed_data(body)
    stream.feed_eof()
    message = types.SimpleNamespace(
        code=status,
        version=module.HttpVersion11,
        headers=multidict.CIMultiDictProxy(multidict.CIMultiDict(pairs)),
        raw_headers=tuple(
            (k.encode("latin-1", "replace"), v.encode("latin-1", "replace")) for k, v in pairs
        ),
    )
    vars(message).update({"reason": phrase or reason_phrase(status)})  # the HTTP status text
    wanted: dict[str, Any] = {
        "writer": None,
        "continue100": None,
        "timer": None,
        "request_info": req.request_info,
        "traces": getattr(req, "_traces", []),
        "loop": req.loop,
        "session": getattr(req, "_session", None),
        "stream_writer": types.SimpleNamespace(output_size=0),
    }
    accepted = params(req.response_class) or []
    kept = {k: v for k, v in wanted.items() if k in accepted}
    response = req.response_class(req.method, req.original_url, **kept)
    return await response.start(Held(message, stream))


def watch(
    ctx: Bound,
    step: Step,
    view: RequestView,
    extra: dict[str, object],
    response: Any,
    *,
    raw: list[bytes] | None = None,
    error: BaseException | None = None,
) -> Any:
    """Watch the reply's body go by, unchanged, and record the call when it ends.

    raw: the body was read already, in these chunks, so the line records the original while the
    agent gets another reply. error: the read failed, and this is why."""
    lock = threading.Lock()
    done: list[bool] = []
    chunks: list[bytes] = []
    size = [0]

    def keep(chunk: bytes) -> None:
        if size[0] < WEB_CAP:
            chunks.append(chunk)
        size[0] += len(chunk)

    def finish(complete: bool) -> None:
        with lock:
            if done:
                return
            done.append(True)
        ctx.open.discard(finish)
        if not complete:
            extra["reply_incomplete"] = True
        try:
            record_web(
                ctx, step, view, response.status, response.headers, extra, b"".join(chunks), size[0]
            )
        except Exception:  # the agent's own call must never fail because of the arithmetic
            extra.update(status=response.status)
        ctx.run.finish(step)

    if raw is not None:
        for chunk in raw:
            keep(chunk)
        if error is not None:
            extra["error"] = error_text(step.call, error, ctx.run.secrets)
        finish(error is None)
        return response
    content = response.content
    if content.at_eof():  # HEAD, 204, 304 and an empty body: nothing will be read
        finish(True)
        return response
    ctx.open.add(finish)

    def broke(exc: Exception) -> None:
        extra["error"] = error_text(step.call, exc, ctx.run.secrets)
        finish(False)

    content.__class__ = watched(type(content), keep, finish, broke)
    for name in ("close", "release"):
        letting_go(response, name, finish)
    return response


def watched(
    base: type,
    keep: Callable[[bytes], None],
    finish: Callable[[bool], None],
    broke: Callable[[Exception], None],
) -> type:
    """A stream class like the real one, whose reads are seen on their way out. It adds no
    state to the instance, so an object already made can take it as its class. A read that
    calls another is counted once."""
    inside = [False]

    def counted(name: str) -> Callable[..., Any]:
        original = getattr(base, name)

        async def read(self: Any, *args: Any, **kwargs: Any) -> Any:
            if inside[0]:
                return await original(self, *args, **kwargs)
            inside[0] = True
            try:
                data = await original(self, *args, **kwargs)
            except Exception as exc:
                partial = getattr(exc, "partial", b"")  # readexactly's, at the end of the body
                if partial:
                    keep(bytes(partial))
                broke(exc)
                raise
            finally:
                inside[0] = False
            keep(bytes(data[0] if isinstance(data, tuple) else data))
            if self.at_eof():
                finish(True)
            return data

        read.__name__ = name
        return read

    original_nowait = base.read_nowait  # type: ignore[attr-defined]

    def read_nowait(self: Any, *args: Any, **kwargs: Any) -> bytes:
        if inside[0]:
            return original_nowait(self, *args, **kwargs)
        try:
            data = original_nowait(self, *args, **kwargs)
        except Exception as exc:
            broke(exc)
            raise
        keep(bytes(data))
        if self.at_eof():
            finish(True)
        return data

    methods: dict[str, Any] = {name: counted(name) for name in READS if hasattr(base, name)}
    methods["read_nowait"] = read_nowait
    methods["__slots__"] = ()
    return type(f"Watched{base.__name__}", (base,), methods)


def letting_go(response: Any, name: str, finish: Callable[[bool], None]) -> None:
    """The reply is closed or released: a body not read to its end is an incomplete reply."""
    original = getattr(response, name)

    def let_go(*args: Any, **kwargs: Any) -> Any:
        try:
            return original(*args, **kwargs)
        finally:
            finish(bool(response.content.at_eof()))

    setattr(response, name, let_go)


async def changed(
    ctx: Bound,
    module: ModuleType,
    step: Step,
    view: RequestView,
    extra: dict[str, object],
    req: Any,
    response: Any,
    planned: Fault,
    auto: bool,
) -> Any:
    """Read the real reply's body and give the agent a changed copy. The reply is read only if
    its headers allow a change, and only up to the cap."""
    headers = list(response.headers.items())
    verdict = changes.web_kind(response.status, view.method, headers)
    length = response.headers.get("content-length", "")
    if not isinstance(verdict, Unchangeable) and length.isdigit() and int(length) > WEB_CAP:
        verdict = Unchangeable("the body is over 10 MB", "data")
    if isinstance(verdict, Unchangeable):
        left_as_it_is(ctx, step, extra, verdict)
        return watch(ctx, step, view, extra, response)
    chunks: list[bytes] = []
    size = 0
    over = False
    try:
        while chunk := await response.content.read(CHUNK):
            chunks.append(chunk)
            size += len(chunk)
            if size > WEB_CAP:
                over = True
                break
    except BaseException as exc:
        watch(ctx, step, view, extra, response, raw=chunks, error=exc)
        raise
    if over:  # it goes on to the agent whole, and is not changed
        left_as_it_is(ctx, step, extra, Unchangeable("the body is over 10 MB", "data"))
        put_back(response.content, chunks)
        return watch(ctx, step, view, extra, response)
    raw = b"".join(chunks)
    encoding = str(response.headers.get("content-encoding", "")).strip().lower()
    unpacked = auto and encoding not in ("", "identity")  # aiohttp unpacked it as it came
    done = changes.change_web(response.status, view.method, headers, raw, planned, decoded=unpacked)
    if isinstance(done, Unchangeable):
        left_as_it_is(ctx, step, extra, done)
        if unpacked:  # its content is unpacked, so the encoding no longer holds
            kept = [(k, v) for k, v in headers if k.lower() not in changes.BODY_HEADERS]
            headers = [*kept, ("content-length", str(len(raw)))]
        new = await response_of(
            module, req, (response.status, headers, raw), phrase=response.reason
        )
    else:
        reply = blob(done.body, ctx.sender, scrub=ctx.run.secrets)
        ctx.run.changed(
            step, Changed(None, done.count, done.parts), reply=reply, status=done.status
        )
        status = done.status or response.status
        said = response.reason if done.status is None else reason_phrase(status)
        new = await response_of(module, req, (status, list(done.headers), done.body), said)
    watch(ctx, step, view, extra, response, raw=chunks)
    return new


def put_back(content: Any, chunks: list[bytes]) -> None:
    """Give the stream back what was read from it, so the agent reads the whole body. A stream
    that cannot take it back is ended with an error, which is what a body that was cut is."""
    unread = getattr(content, "unread_data", None)
    if unread is None:
        raise RuntimeError("this aiohttp cannot take back what was read, so the body is lost")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        for chunk in reversed(chunks):
            unread(chunk)
