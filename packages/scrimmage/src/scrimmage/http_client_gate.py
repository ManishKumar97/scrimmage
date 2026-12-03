# pyright: standard, reportPrivateUsage=true
"""The gate at the standard library's HTTP client: http.client's request and getresponse.

urllib.request, slack_sdk, the standard library's own users and any program that opens an
http.client connection send through these two calls. The request is decided in `request`,
before the connection is opened, by the web rule every client shares: a GET or a HEAD runs,
anything else is refused unless the test lists it or mocks it. A mock or a fault is held on the
connection and handed out by `getresponse`, as a reply the library parsed itself, so a mock
opens no socket. urllib3 has its own `request` and is gated at its pool; a request that gate
decided is left alone here. The SDK never imports a client: the hook patches the module when
the agent imports it. A request built by hand, with putrequest and endheaders as xmlrpc.client
builds one, never reaches `request`: it is left to the observer, which names it and decides
nothing.
"""

import contextlib
import dataclasses
import errno
import io
import os
import socket
import threading
from collections.abc import Callable
from contextvars import ContextVar
from types import ModuleType
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from scrimmage import changes, delay, hooks, ungated, urllib3_gate
from scrimmage.changes import Changed, Unchangeable
from scrimmage.config import Fault, slow_seconds
from scrimmage.http_gate import (
    GATED,
    WEB_CAP,
    Bound,
    Context,
    RequestView,
    left_as_it_is,
    params,
    prepare_view,
    reason_phrase,
    record_web,
    refuse,
    settle_reply,
)
from scrimmage.state import Step, blob, carried, error_text
from scrimmage.ungated import decided
from scrimmage.urllib3_gate import elsewhere, view_of, web_answer

CHUNK = 64 * 1024
# The names the gate calls the replaced functions with. A release that drops one stops the program.
WANTED = ("method", "url", "body", "headers", "encode_chunked")
HELD = "_scrimmage_pending"  # the attribute a connection holds what its request decided in
SKIPPED = ("transfer-encoding", "connection", "keep-alive")  # a mock's body is not framed


class Via(NamedTuple):
    """What the gate knows of where a connection goes, in the shape urllib3's view reads."""

    scheme: str
    proxy: Any = None


class Proxy(NamedTuple):
    host: str
    port: int
    scheme: str


class Sent:
    """A real request on the wire, waiting for its reply."""

    def __init__(
        self,
        bound: Bound,
        step: Step,
        view: RequestView,
        extra: dict[str, object],
        change: Fault | None,
    ) -> None:
        self.bound, self.step, self.view, self.extra, self.change = bound, step, view, extra, change
        self.lock = threading.Lock()
        self.ended = False

    def abandon(self, complete: bool) -> None:
        """At exit: the reply was never asked for, and the call is still one that was made."""
        del complete
        with self.lock:
            if self.ended:
                return
            self.ended = True
        self.extra["reply_incomplete"] = True
        self.bound.run.finish(self.step)


@dataclasses.dataclass
class Held:
    """What `request` decided, for `getresponse` to give: an error, a built reply or a sent
    request. A mock and a fault open no connection."""

    error: BaseException | None = None
    answer: tuple[int, dict[str, str], bytes] | None = None
    sent: Sent | None = None
    method: str = "GET"


def gatable(module: ModuleType) -> bool:
    """The functions the gate replaces exist and take every argument it reads by name."""
    cls = getattr(module, "HTTPConnection", None)
    names = params(getattr(cls, "request", None))
    reply = params(getattr(cls, "getresponse", None))
    return (
        names is not None
        and names[:1] == ["self"]
        and set(WANTED) <= set(names)
        and reply is not None
        and reply[:1] == ["self"]
        and hasattr(module, "HTTPResponse")
    )


def install(ctx: Context) -> None:
    hooks.on_import("http.client", lambda module: patch(module, ctx))
    hooks.on_import("urllib.request", patch_urllib)


def patch(module: ModuleType, ctx: Context) -> None:
    cls = module.HTTPConnection
    original: Any = getattr(cls, "request", None)
    if getattr(original, GATED, False):
        return
    if not gatable(module):
        ctx.process.structure(
            "http.client",
            "this Python's http.client does not have the functions Scrimmage gates, so its "
            "calls cannot be checked, and the program is stopped",
            ctx.stop,
        )
        return
    answer: Any = cls.getresponse
    https = getattr(module, "HTTPSConnection", ())

    def request(
        self: Any,
        method: str,
        url: str,
        body: Any = None,
        headers: Any = None,
        *,
        encode_chunked: bool = False,
    ) -> Any:
        sent = {} if headers is None else headers

        def go() -> Any:
            return original(self, method, url, body, sent, encode_chunked=encode_chunked)

        if ungated.owned() or urllib3_gate.PASSED.get():
            return go()
        if getattr(self, HELD, None) is not None:  # as http.client says it, before anything
            raise module.CannotSendRequest("Request-sent")
        if vars(self).get("_HTTPConnection__state", "Idle") != "Idle":
            return go()  # not ready for a request: http.client says so, and nothing is sent
        carried = {"body": text_body(body), "headers": sent}
        via = Via("https" if isinstance(self, https) else "http", forwarding_proxy())
        view = view_of(via, self, str(method), str(url), carried)
        if ungated.covered(view):  # the request a gate above decided is the one sent here
            with ungated.vouching(self):
                return go()
        prepared = prepare_view(
            ctx, view, f"thread-{threading.get_ident()}", unbudgeted=ungated.library_of
        )
        if prepared is None:
            with decided(view, conn=self):
                return go()
        bound, step, extra = prepared
        if elsewhere(via, self, str(url)):
            bound.run.refuse(step, "unsupported_request")
            refuse(
                bound.run,
                step,
                f"{view.method} {view.raw_path} is sent on a connection to {self.host} while its "
                f"URL names {urlsplit(str(url)).hostname}, and no proxy was named for it, so what "
                "the test decided is not what would be sent; send it through a proxy handler, "
                "requests or httpx",
            )
        change = None
        mode = step.decision.action
        if step.decision.under is not None:  # a carried fault: the call goes as the baseline's
            mode = step.decision.under
            change, stalled = slowed(bound, step, self)
            if stalled is not None:  # the wait ran past the caller's timeout: it is the read's
                setattr(self, HELD, Held(error=stalled))
                return None
        if mode == "fault":
            planned = bound.run.plan.faults[step.decision.fault or 0]
            if planned.do in ("refused", "dns"):  # raised where the connect would fail
                # A real failed connect leaves the connection with its request sent and no reply
                # coming: another request on it is refused as http.client refuses it.
                if "_HTTPConnection__state" in vars(self):
                    vars(self)["_HTTPConnection__state"] = "Request-sent"
                bound.run.fail(step, connection_failure(planned.do))
            if planned.do in ("reset", "timeout"):  # raised where the reply is waited for
                failure = (
                    read_failure(self, https)
                    if planned.do == "timeout"
                    else connection_failure("reset")
                )
                bound.run.finish(step, error=failure)
                setattr(self, HELD, Held(error=failure))
                return None
            made = settle_reply(bound, step, view.method, extra, web_answer(planned))
            setattr(self, HELD, Held(answer=made, method=view.method))
            return None
        if mode == "mock":
            made = urllib3_gate.mock_reply(bound, step, view, extra, change)
            setattr(self, HELD, Held(answer=made, method=view.method))
            return None
        pending = Sent(bound, step, view, extra, change)
        try:
            with decided(view, conn=self):
                result = go()
        except BaseException as exc:
            bound.run.finish(step, error=exc)
            raise
        bound.open.add(pending.abandon)
        setattr(self, HELD, Held(sent=pending, method=view.method))
        return result

    def getresponse(self: Any) -> Any:
        held = getattr(self, HELD, None)
        if held is None:
            return answer(self)
        setattr(self, HELD, None)
        if held.error is not None:
            raise held.error
        if held.answer is not None:
            return built(self, held.method, *held.answer)
        sent = held.sent
        assert sent is not None
        with sent.lock:
            sent.ended = True
        sent.bound.open.discard(sent.abandon)
        try:
            response = answer(self)
        except BaseException as exc:
            sent.bound.run.finish(sent.step, error=exc)
            raise
        if sent.change is not None:
            return changed(sent, response)
        return watch(sent.bound, sent.step, sent.view, sent.extra, response)

    shut: Any = cls.close

    def close(self: Any) -> None:
        held = getattr(self, HELD, None)
        if held is not None:  # the connection ends: a request sent and never answered is over
            setattr(self, HELD, None)
            if held.sent is not None:
                held.sent.bound.open.discard(held.sent.abandon)
                held.sent.abandon(False)
        shut(self)

    setattr(request, GATED, True)
    cls.request = request
    cls.getresponse = getresponse
    cls.close = close


def forwarding_proxy() -> Proxy | None:
    """The proxy urllib.request is sending this request through, which it names by setting the
    request's host to the proxy's and its selector to the whole URL."""
    return PROXY.get()


def patch_urllib(module: ModuleType) -> None:
    """AbstractHTTPHandler.do_open, to learn which proxy a request goes through. It decides
    nothing and changes nothing."""
    handler = getattr(module, "AbstractHTTPHandler", None)
    original = getattr(handler, "do_open", None)
    if handler is None or original is None or getattr(original, GATED, False):
        return

    def do_open(self: Any, http_class: Any, req: Any, **kwargs: Any) -> Any:
        proxy = None
        with contextlib.suppress(Exception):
            if str(req.selector).startswith(("http://", "https://")) and req.host:
                found = urlsplit("//" + str(req.host))
                # set_proxy gave the request the proxy's scheme as its type.
                scheme = str(req.type)
                port = found.port or (443 if scheme == "https" else 80)
                proxy = Proxy(found.hostname or "", port, scheme)
        token = PROXY.set(proxy)
        try:
            return original(self, http_class, req, **kwargs)
        finally:
            PROXY.reset(token)

    setattr(do_open, GATED, True)
    handler.do_open = do_open


PROXY: ContextVar[Proxy | None] = carried(ContextVar("scrimmage_urllib_proxy", default=None))


def text_body(body: Any) -> bytes | None:
    """The body as http.client sends it, when it is held whole: bytes, or text in latin-1."""
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    if isinstance(body, str):
        return body.encode("iso-8859-1", "replace")
    return None


def read_timeout(conn: Any) -> float | None:
    """The socket timeout the connection carries, which a slow server would run into."""
    value = getattr(conn, "timeout", None)
    if value is getattr(socket, "_GLOBAL_DEFAULT_TIMEOUT", None):  # the default: not given
        value = socket.getdefaulttimeout()
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def read_failure(conn: Any, https: Any) -> Exception:
    """What a server that did not answer leaves: the socket's own timeout, with the wording a
    TLS socket gives."""
    return TimeoutError("The read operation timed out" if isinstance(conn, https) else "timed out")


def connection_failure(word: str) -> Exception:
    """The error a failed connection raises, as the socket raises it."""
    if word == "dns":
        return socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    if word == "refused":
        return ConnectionRefusedError(errno.ECONNREFUSED, os.strerror(errno.ECONNREFUSED))
    return ConnectionResetError(errno.ECONNRESET, os.strerror(errno.ECONNRESET))


def slowed(ctx: Bound, step: Step, conn: Any) -> tuple[Fault | None, Exception | None]:
    """Under a carried fault, before the request is sent: wait if the fault is slow. Returns
    the fault if it changes the reply. A wait that runs past the connection's timeout returns
    the read's error, for getresponse to raise; any other end of the wait is raised here."""
    planned = ctx.run.plan.faults[step.decision.fault or 0]
    seconds = slow_seconds(planned.do)
    if seconds is None:
        return planned, None
    made: list[Exception] = []

    def timed_out() -> Exception:
        made.append(TimeoutError("timed out"))
        return made[0]

    try:
        delay.wait_sync(
            ctx.run, step, seconds, read_timeout=read_timeout(conn), timed_out=timed_out
        )
    except BaseException as exc:
        ctx.run.finish(step, error=exc)
        if made and exc is made[0]:
            return None, made[0]
        raise
    return None, None


class Wire:
    """The socket a reply is read from: a file of bytes, as the connection's own is."""

    def __init__(self, raw: io.RawIOBase | io.BytesIO) -> None:
        self.raw = raw

    def makefile(self, *args: Any, **kwargs: Any) -> io.BufferedReader:
        del args, kwargs
        return io.BufferedReader(self.raw)  # type: ignore[arg-type]


def head_of(status: int, reason: str, headers: list[tuple[str, str]]) -> bytes:
    """A status line and headers, with no line break a value could carry."""

    def clean(text: str) -> str:
        return text.replace("\r", " ").replace("\n", " ")

    lines = "".join(f"{clean(k)}: {clean(v)}\r\n" for k, v in headers)
    return f"HTTP/1.1 {status} {clean(reason)}\r\n{lines}\r\n".encode("latin-1", "replace")


def framed(
    headers: dict[str, str] | list[tuple[str, str]], body: bytes | None
) -> list[tuple[str, str]]:
    """The headers of a reply, each name once with the last value, and no framing of another
    kind. body: the body the reply holds whole, whose length is then stated."""
    pairs = list(headers.items()) if isinstance(headers, dict) else list(headers)
    kept: dict[str, tuple[str, str]] = {}
    for name, value in pairs:
        low = name.lower()
        if low in SKIPPED or (body is not None and low == "content-length"):
            continue
        kept[low] = (name, value)
    out = list(kept.values())
    if body is not None:
        out.append(("Content-Length", str(len(body))))
    return out


def built(conn: Any, method: str, status: int, headers: dict[str, str], body: bytes) -> Any:
    """A reply the library parses itself, from bytes: begin() reads the status line and the
    headers as it does from a socket. No connection is opened or touched."""
    head = head_of(status, reason_phrase(status), framed(headers, None))
    response = conn.response_class(Wire(io.BytesIO(head + body)), method=method)
    response.begin()
    return response


def changed(sent: Sent, response: Any) -> Any:
    """Read the real reply's body, raw, and give the agent a changed copy. The reply is read
    only if its headers allow a change, and only up to the cap."""
    ctx, step, view, extra = sent.bound, sent.step, sent.view, sent.extra
    planned = sent.change
    assert planned is not None
    headers = response.getheaders()
    verdict = changes.web_kind(response.status, view.method, headers)
    length = response.getheader("content-length", "") or ""
    if not isinstance(verdict, Unchangeable) and length.isdigit() and int(length) > WEB_CAP:
        verdict = Unchangeable("the body is over 10 MB", "data")
    if isinstance(verdict, Unchangeable):
        left_as_it_is(ctx, step, extra, verdict)
        return watch(ctx, step, view, extra, response)
    chunks: list[bytes] = []
    size = 0
    over = False
    try:
        while chunk := response.read(CHUNK):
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
        replay = Replay(chunks, response)
        new = built_from(view.method, response, replay, headers)
        return watch(ctx, step, view, extra, new)
    raw = b"".join(chunks)
    done = changes.change_web(response.status, view.method, headers, raw, planned)
    if isinstance(done, Unchangeable):
        left_as_it_is(ctx, step, extra, done)
        new = built_from(view.method, response, raw, headers, body=raw)
    else:
        reply = blob(done.body, ctx.sender, scrub=ctx.run.secrets)
        ctx.run.changed(
            step, Changed(None, done.count, done.parts), reply=reply, status=done.status
        )
        new = built_from(
            view.method, response, done.body, list(done.headers), body=done.body, status=done.status
        )
    watch(ctx, step, view, extra, response, raw=chunks)
    return new


class Replay(io.RawIOBase):
    """The chunks already read, then the rest of the real reply: a body over the cap goes on to
    the agent whole this way, with nothing buffered past the cap."""

    def __init__(self, chunks: list[bytes], rest: Any) -> None:
        self.held = b"".join(chunks)
        self.rest = rest

    def prepend(self, head: bytes) -> None:
        self.held = head + self.held

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        if not self.held:
            self.held = self.rest.read(len(buffer))
        count = min(len(buffer), len(self.held))
        buffer[:count] = self.held[:count]
        self.held = self.held[count:]
        return count

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.rest.close()
        super().close()


def built_from(
    method: str,
    real: Any,
    source: Any,
    headers: list[tuple[str, str]],
    *,
    body: bytes | None = None,
    status: int | None = None,
) -> Any:
    """A reply like the real one with another body, and the headers that go with it. A body held
    whole states its length; one that is not is a stream read to its end."""
    code = real.status if status is None else status
    reason = real.reason if status is None else reason_phrase(code)
    if body is not None:
        head = head_of(code, reason, framed(headers, body))
        raw: Any = io.BytesIO(head + body)
    else:
        kept = [x for x in framed(headers, None) if x[0].lower() != "content-length"]
        source.prepend(head_of(code, reason, [*kept, ("Connection", "close")]))
        raw = source
    response = type(real)(Wire(raw), method=method)
    response.begin()
    return response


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
    headers = response.headers  # urllib.request later gives .msg the reason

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
            record_web(ctx, step, view, response.status, headers, extra, b"".join(chunks), size[0])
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
    if response.isclosed() or response.length == 0:  # HEAD, 204, 304, empty: nothing to read
        finish(True)
        return response
    ctx.open.add(finish)
    wrap_reads(response, keep, finish, ctx, step, extra)
    return response


def wrap_reads(
    response: Any,
    keep: Callable[[bytes], None],
    finish: Callable[[bool], None],
    ctx: Bound,
    step: Step,
    extra: dict[str, object],
) -> None:
    """Put the reply's own read calls on the instance, so each chunk is seen on its way out.
    A call one of them makes to another is counted once."""
    inside = threading.local()

    def broke(exc: Exception) -> None:
        extra["error"] = error_text(step.call, exc, ctx.run.secrets)
        finish(False)

    def counted(name: str, *, into: bool) -> None:
        original = getattr(response, name)

        def read(*args: Any, **kwargs: Any) -> Any:
            if getattr(inside, "on", False):
                return original(*args, **kwargs)
            inside.on = True
            try:
                data = original(*args, **kwargs)
            except Exception as exc:
                broke(exc)
                raise
            finally:
                inside.on = False
            got = data
            if into:  # readinto fills the caller's buffer and returns how many
                target = args[0] if args else kwargs.get("b")
                got = bytes(memoryview(target or b"")[: int(data or 0)])
            if got:
                keep(bytes(got))
            if not data or response.isclosed():
                finish(True)
            return data

        setattr(response, name, read)

    counted("read", into=False)
    counted("read1", into=False)
    counted("readinto", into=True)
    counted("readinto1", into=True)
    close = response.close

    def closing() -> None:
        ended = response.isclosed()
        try:
            close()
        finally:
            finish(ended)

    response.close = closing
