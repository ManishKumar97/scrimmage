# pyright: standard, reportPrivateUsage=true
"""The gate at urllib3's one send point, HTTPConnectionPool._make_request.

urllib3 sends every attempt of every request through it, so requests, the kubernetes client, the
docker SDK and any other library on urllib3 are decided here, one attempt or one redirect hop at
a time. It sits below urllib3's retries and above its connection: a mock or a refusal opens no
socket, an injected fault meets urllib3's Retry and requests' error mapping exactly as a real one
does, and a real call goes on untouched. The decision is the web rule every client shares: a GET
or a HEAD runs, anything else is refused unless the test lists it or mocks it. The SDK never
imports urllib3: the hook patches it when the agent imports it.
"""

import contextlib
import errno
import io
import json
import os
import socket
import sys
import threading
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from types import ModuleType
from typing import Any
from urllib.parse import unquote, urlsplit

from scrimmage import changes, delay, hooks, ungated
from scrimmage.changes import Changed, Unchangeable
from scrimmage.config import CONNECTION, Fault, slow_seconds
from scrimmage.http_gate import (
    BROKEN_WEB_BODY,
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
from scrimmage.state import Step, blob, carried, error_text
from scrimmage.ungated import decided

# The minor versions this release was tested with, per library. requests gates nothing of its
# own: it sits on urllib3, and its error mapping is what the fault tests check.
TESTED = {"urllib3": ((2, 0), (2, 8)), "requests": ((2, 32), (2, 34))}
# What the gate reads from a call by name. A release that drops one stops the program.
WANTED = (
    "conn",
    "method",
    "url",
    "body",
    "headers",
    "retries",
    "timeout",
    "preload_content",
    "decode_content",
    "enforce_content_length",
)
# Pools made by these libraries are not plain web requests: botocore sends every AWS call as a
# POST, so the method says nothing of read or write. They stay reported, not decided.
PASSED_THROUGH = ("botocore",)
CHUNK = 64 * 1024
# True while a pool of a passed-through library sends, so the connection it uses is left to the
# observer of what goes around the gate.
PASSED: ContextVar[bool] = carried(ContextVar("scrimmage_web_passed", default=False))


def gatable(module: ModuleType) -> bool:
    """The function the gate replaces exists and takes every argument it reads by name."""
    pool = getattr(module, "HTTPConnectionPool", None)
    names = params(getattr(pool, "_make_request", None))
    return names is not None and names[:1] == ["self"] and set(WANTED) <= set(names)


def install(ctx: Context) -> None:
    hooks.on_import("urllib3.connectionpool", lambda module: patch(module, ctx))
    hooks.on_import("urllib3.connection", lambda module: patch_connection(module, ctx))
    hooks.on_import("requests", lambda module: ctx.process.newer_version(
        "requests", version(module), TESTED["requests"]
    ))  # fmt: skip


def patch(module: ModuleType, ctx: Context) -> None:
    pool = module.HTTPConnectionPool
    original: Any = getattr(pool, "_make_request", None)
    if getattr(original, GATED, False):
        return
    named = f"urllib3 {version_text()}"
    if not gatable(module):
        message = (
            f"{named} does not have the functions Scrimmage gates, so its calls cannot be "
            "checked, and the program is stopped"
        )
        ctx.process.structure("urllib3", message, ctx.stop)
        return
    ctx.process.newer_version("urllib3", urllib3_version(), TESTED["urllib3"])
    names = [n for n in params(original) or [] if n not in ("self", "conn", "method", "url")]

    def gate(self: Any, conn: Any, method: str, url: str, *args: Any, **kwargs: Any) -> Any:
        if passes_through(self):
            token = PASSED.set(True)
            try:
                return original(self, conn, method, url, *args, **kwargs)
            finally:
                PASSED.reset(token)
        called = {**dict(zip(names, args, strict=False)), **kwargs}
        view = view_of(self, conn, method, url, called)
        if ungated.covered(view):  # the request a gate above decided is the one sent here
            with ungated.vouching(conn):
                return original(self, conn, method, url, *args, **kwargs)
        socket = (str(getattr(conn, "host", "")), getattr(conn, "port", None))
        prepared = prepare_view(
            ctx, view, f"thread-{threading.get_ident()}", unbudgeted=ungated.library_of
        )
        if prepared is None:
            with decided(view, socket, conn=conn):
                return original(self, conn, method, url, *args, **kwargs)
        bound, step, extra = prepared
        if elsewhere(self, conn, url):
            bound.run.refuse(step, "unsupported_request")
            refuse(
                bound.run,
                step,
                f"{view.method} {view.raw_path} names {urlsplit(url).hostname} in its URL but "
                f"this connection goes to {conn.host}, so what the test decided is not what "
                "would be sent",
            )
        change = None
        mode = step.decision.action
        if step.decision.under is not None:  # a carried fault: the call goes as the baseline's
            mode = step.decision.under
            change = slowed(bound, step, self, url, called)
        if mode == "fault":
            return fault(bound, module, step, view, extra, self, conn, url, called)
        if mode == "mock":
            return mocked(bound, step, view, extra, self, url, called, change)
        try:
            with decided(view, socket, conn=conn):
                response = original(self, conn, method, url, *args, **kwargs)
        except BaseException as exc:
            bound.run.finish(step, error=exc)
            raise
        if change is not None:
            return changed(bound, step, view, extra, called, response, change)
        return watch(bound, step, view, extra, response)

    setattr(gate, GATED, True)
    pool._make_request = gate


def patch_connection(module: ModuleType, ctx: Context) -> None:
    """HTTPConnection.request: a request sent on a connection the program opened itself, with no
    pool. A request a pool sends is decided already, and passes."""
    cls = module.HTTPConnection
    original = cls.request
    if getattr(original, GATED, False):
        return

    def request(
        self: Any, method: str, url: str, body: Any = None, headers: Any = None, **kwargs: Any
    ) -> Any:
        if PASSED.get():
            return original(self, method, url, body, headers, **kwargs)
        view = view_of(None, self, method, url, {"body": body, "headers": headers})
        if ungated.covered(view):  # a pool or a gate above decided this very request
            with ungated.vouching(self):
                return original(self, method, url, body, headers, **kwargs)
        prepared = prepare_view(
            ctx, view, f"thread-{threading.get_ident()}", unbudgeted=ungated.library_of
        )
        if prepared is None:
            with decided(view, conn=self):
                return original(self, method, url, body, headers, **kwargs)
        bound, step, _ = prepared
        mode = step.decision.under or step.decision.action
        if mode == "fault":
            planned = bound.run.plan.faults[step.decision.fault or 0]
            if planned.do in CONNECTION:
                bound.run.fail(step, connection_failure(self, planned.do))
        if elsewhere(None, self, url):
            bound.run.refuse(step, "unsupported_request")
            refuse(
                bound.run,
                step,
                f"{view.method} {view.raw_path} is sent on a connection with no pool, and its "
                f"URL names {urlsplit(url).hostname} while the socket goes to {self.host}, so "
                "what the test decided is not what would be sent; send it through a pool",
            )
        if mode in ("fault", "mock") or step.decision.under is not None:
            bound.run.refuse(step, "unsupported_request")
            refuse(
                bound.run,
                step,
                f"{view.method} {view.raw_path} is sent on a connection with no pool, and a "
                "mock or a fault cannot be given to it, so it is refused; send it through a "
                "pool, or through requests or httpx",
            )
        try:
            with decided(view, conn=self):
                result = original(self, method, url, body, headers, **kwargs)
        except BaseException as exc:
            bound.run.finish(step, error=exc)
            raise
        bound.run.finish(step)
        return result

    setattr(request, GATED, True)
    cls.request = request


def elsewhere(pool: Any, conn: Any, url: str) -> bool:
    """The URL names a host other than the one the connection goes to, with no proxy to take it
    there. The request line would say one host and the socket would reach another."""
    if not url.startswith(("http://", "https://")) or getattr(conn, "_tunnel_host", None):
        return False
    if proxied(pool, conn):
        return False
    return bare_host(urlsplit(url).hostname) != bare_host(getattr(conn, "host", ""))


def bare_host(value: Any) -> str:
    """A host as compared: lower case, with no dot at its end and no brackets round an IPv6
    address, which a URL's host keeps and a connection's does not."""
    return str(value or "").lower().strip("[]").rstrip(".")


def proxied(pool: Any, conn: Any) -> bool:
    """A forwarding proxy: the pool names one, and the connection really goes to it. A pool's
    `proxy` is a public attribute anyone can set, so it is believed only when the socket matches."""
    proxy = getattr(pool, "proxy", None)
    if proxy is None or getattr(conn, "_tunnel_host", None):
        return False
    port = getattr(proxy, "port", None) or (443 if getattr(proxy, "scheme", "") == "https" else 80)
    return bare_host(getattr(proxy, "host", None)) == bare_host(
        getattr(conn, "host", None)
    ) and port == getattr(conn, "port", None)


def urllib3_version() -> tuple[int, int] | None:
    return version(sys.modules.get("urllib3._version") or sys.modules["urllib3"])


def version_text() -> str:
    found = sys.modules.get("urllib3._version") or sys.modules.get("urllib3")
    return str(getattr(found, "__version__", "?"))


def passes_through(pool: Any) -> bool:
    """A pool of a library whose requests the web rule cannot read."""
    return any(cls.__module__.partition(".")[0] in PASSED_THROUGH for cls in type(pool).__mro__)


def view_of(pool: Any, conn: Any, method: str, url: str, called: dict[str, Any]) -> RequestView:
    """The request as the gate decides it: the target host, not the proxy's, and the method on
    the wire for this hop."""
    absolute = url.startswith(("http://", "https://"))
    split = urlsplit(url) if absolute else None
    # Only a forwarding proxy is given the target in the URL. Anywhere else the socket goes to
    # the connection's host, whatever the URL says.
    tunnel = getattr(conn, "_tunnel_host", None)
    forwarding = split is not None and proxied(pool, conn)
    host = (
        (
            str(tunnel)
            if tunnel
            else (split.hostname or "")
            if forwarding and split is not None
            else str(getattr(conn, "host", ""))
        )
        .lower()
        .rstrip(".")
    )
    with contextlib.suppress(UnicodeError):
        host = host.encode("ascii").decode() if host.isascii() else host.encode("idna").decode()
    raw = (split.path if split is not None else url.partition("?")[0]) or "/"
    query = split.query if split is not None else url.partition("?")[2]
    own = str(getattr(pool, "scheme", None) or getattr(conn, "scheme", None) or "http")
    scheme = split.scheme if forwarding and split is not None else own
    port = (
        (split.port or (443 if scheme == "https" else 80))
        if forwarding and split is not None
        else getattr(conn, "_tunnel_port", None) or getattr(conn, "port", None)
        if tunnel
        else getattr(conn, "port", None)
    )
    body = called.get("body")
    sent = (
        bytes(body)
        if isinstance(body, (bytes, bytearray))
        else body.encode()
        if isinstance(body, str)
        else None
    )
    headers = called.get("headers")
    if headers is None:
        headers = getattr(pool, "headers", None) or {}
    return RequestView(
        method=str(method).upper(),
        scheme=scheme,
        host=host,
        port=port,
        path=unquote(raw),
        raw_path=raw,
        query=query.encode(),
        body=sent,
        headers={str(k).lower(): str(v) for k, v in dict(headers).items()},
    )


def read_timeout(pool: Any, called: dict[str, Any]) -> float | None:
    """The read timeout the call carries, which a slow server would run into."""
    # The library is loaded when a gate runs, so it is read from sys.modules, never imported.
    default = sys.modules["urllib3.util.timeout"]._DEFAULT_TIMEOUT

    try:
        timeout = pool._get_timeout(called.get("timeout", default))
        timeout.start_connect()  # as _make_request does, so a total timeout can be split
        value = timeout.read_timeout
    except Exception:  # a timeout object this version does not give: none known
        return None
    return float(value) if isinstance(value, (int, float)) else None


def read_timed_out(pool: Any, url: str, called: dict[str, Any]) -> Exception:
    """urllib3's error for a server that did not answer, built as _raise_timeout builds it: from
    the socket's own timeout, which is also the context the real raise leaves."""
    ReadTimeoutError = sys.modules["urllib3.exceptions"].ReadTimeoutError

    asked = read_timeout(pool, called)
    error = ReadTimeoutError(pool, url, f"Read timed out. (read timeout={asked})")
    below = TimeoutError("The read operation timed out" if pool.scheme == "https" else "timed out")
    return chained(error, cause=below, context=below)


def connection_failure(conn: Any, word: str) -> Exception:
    """urllib3's error for a connection that failed, chained as a real one is."""
    exceptions = sys.modules["urllib3.exceptions"]
    NameResolutionError = exceptions.NameResolutionError
    NewConnectionError = exceptions.NewConnectionError

    if word == "dns":
        below = socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return chained(NameResolutionError(str(conn.host), conn, below), below, below)
    if word == "refused":
        refused = ConnectionRefusedError(errno.ECONNREFUSED, os.strerror(errno.ECONNREFUSED))
        error = NewConnectionError(conn, f"Failed to establish a new connection: {refused}")
        return chained(error, refused, refused)
    # A reset is the socket's own error, raised as it is from the read of the reply.
    return ConnectionResetError(errno.ECONNRESET, os.strerror(errno.ECONNRESET))


def fault(
    ctx: Bound,
    module: ModuleType,
    step: Step,
    view: RequestView,
    extra: dict[str, object],
    pool: Any,
    conn: Any,
    url: str,
    called: dict[str, Any],
) -> Any:
    """Build the failure the library would see from a real outage, or the reply a fault is.
    Nothing is sent."""
    planned = ctx.run.plan.faults[step.decision.fault or 0]
    if planned.do == "timeout":
        ctx.run.fail(step, read_timed_out(pool, url, called))
    if planned.do in CONNECTION:
        ctx.run.fail(step, connection_failure(conn, planned.do))
    made = settle_reply(ctx, step, view.method, extra, web_answer(planned))
    return response_of(pool, url, view, called, made)


def web_answer(planned: Fault) -> tuple[int, dict[str, str], bytes]:
    """What a fault that is a reply gives a web request: a status, an empty 200 or a cut body."""
    if planned.do == "empty":  # a broken backend's reply: no body, and nothing says its type
        return 200, {}, b""
    if planned.do == "bad body":
        return 200, {"content-type": "application/json; charset=utf-8"}, BROKEN_WEB_BODY
    status = int(planned.do.split()[1])
    headers = {"content-type": "text/plain; charset=utf-8"}
    if planned.retry_after is not None:  # whole seconds, the header's delay form
        headers["retry-after"] = str(planned.retry_after)
    return status, headers, reason_phrase(status).encode()


def response_of(
    pool: Any,
    url: str,
    view: RequestView,
    called: dict[str, Any],
    answer: tuple[int, dict[str, str], bytes],
) -> Any:
    """A urllib3 reply over bytes, left unread when the caller asked for it unread, so
    stream=True and iter_content work. It holds no connection: the one the pool lent goes back
    unopened."""
    urllib3 = sys.modules["urllib3"]

    status, headers, sent = answer
    given = called.get("response_conn")
    if given is not None:
        pool._put_conn(given)  # a mock never touched it, so it is as it was
    wanted = {
        "body": io.BytesIO(sent),
        "headers": headers,
        "status": status,
        "version": 11,
        "version_string": "HTTP/1.1",
        "preload_content": called.get("preload_content", True),
        "decode_content": called.get("decode_content", True),
        "retries": called.get("retries"),
        "enforce_content_length": called.get("enforce_content_length", True),
        "request_method": view.method,
        "request_url": url,
        "pool": pool,
        "reason": reason_phrase(status),  # the HTTP status text, not a refusal reason
    }
    accepted = params(urllib3.HTTPResponse) or []
    kept = {k: v for k, v in wanted.items() if k in accepted}
    return urllib3.HTTPResponse(**kept)


def mocked(
    ctx: Bound,
    step: Step,
    view: RequestView,
    extra: dict[str, object],
    pool: Any,
    url: str,
    called: dict[str, Any],
    change: Fault | None = None,
) -> Any:
    """Build the test's fixed reply, or a fault's. Nothing is sent. change: the fault that
    changes the reply on its way to the agent, while the line records the mock's own."""
    made = mock_reply(ctx, step, view, extra, change)
    return response_of(pool, url, view, called, made)


def mock_reply(
    ctx: Bound,
    step: Step,
    view: RequestView,
    extra: dict[str, object],
    change: Fault | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """The test's fixed reply as (status, headers, body), recorded on the line. Every client
    that is gated builds its own reply type from it."""
    mock = ctx.run.plan.mocks[step.decision.mock or 0]
    headers = dict(mock.headers)
    kind = None
    if mock.json is not None:
        body = json.dumps(mock.json).encode()
        kind = "application/json"
    else:
        body = (mock.text or "").encode()
        if mock.text is not None:
            kind = "text/plain; charset=utf-8"
    if kind is not None and "content-type" not in {name.lower() for name in headers}:
        headers["content-type"] = kind
    answer = (mock.status, headers, body)
    original = None
    if change is not None:
        done = changes.change_web(mock.status, view.method, list(headers.items()), body, change)
        if isinstance(done, Unchangeable):
            left_as_it_is(ctx, step, extra, done)
        else:
            ctx.run.changed(step, Changed(None, done.count, done.parts))
            answer, original = (mock.status, dict(done.headers), done.body), body
    return settle_reply(ctx, step, view.method, extra, answer, original)


def slowed(ctx: Bound, step: Step, pool: Any, url: str, called: dict[str, Any]) -> Fault | None:
    """Under a carried fault, before the request is sent: wait if the fault is slow. Returns the
    fault if it changes the reply. A wait cut short ends the call, with its line."""
    planned = ctx.run.plan.faults[step.decision.fault or 0]
    seconds = slow_seconds(planned.do)
    if seconds is None:
        return planned
    try:
        delay.wait_sync(
            ctx.run,
            step,
            seconds,
            read_timeout=read_timeout(pool, called),
            timed_out=lambda: read_timed_out(pool, url, called),
        )
    except BaseException as exc:
        ctx.run.finish(step, error=exc)
        raise
    return None


def changed(
    ctx: Bound,
    step: Step,
    view: RequestView,
    extra: dict[str, object],
    called: dict[str, Any],
    response: Any,
    planned: Fault,
) -> Any:
    """Read the real reply's body, raw, and give the agent a changed copy. The reply is read
    only if its headers allow a change, and only up to the cap."""
    headers = list(response.headers.items())
    verdict = changes.web_kind(response.status, view.method, headers)
    length = response.headers.get("content-length", "")
    if not isinstance(verdict, Unchangeable) and length.isdigit() and int(length) > WEB_CAP:
        verdict = Unchangeable("the body is over 10 MB", "data")
    if isinstance(verdict, Unchangeable):
        left_as_it_is(ctx, step, extra, verdict)
        return watch(ctx, step, view, extra, response)
    loaded = getattr(response, "_body", None)  # a reply preloaded: its content is unpacked
    chunks: list[bytes] = [] if loaded is None else [loaded]
    size = over = 0
    if loaded is None:
        try:
            for chunk in response.stream(CHUNK, decode_content=False):
                chunks.append(chunk)
                size += len(chunk)
                if size > WEB_CAP:
                    over = 1
                    break
        except BaseException as exc:
            watch(ctx, step, view, extra, response, raw=chunks, error=exc)
            raise
    if over:  # it goes on to the agent whole, and is not changed
        left_as_it_is(ctx, step, extra, Unchangeable("the body is over 10 MB", "data"))
        new = rebuilt(response, Replay(chunks, response), called, headers)
        return watch(ctx, step, view, extra, new)
    raw = b"".join(chunks)
    done = changes.change_web(
        response.status, view.method, headers, raw, planned, decoded=loaded is not None
    )
    if isinstance(done, Unchangeable):
        left_as_it_is(ctx, step, extra, done)
        if loaded is not None:  # its content is unpacked, so the encoding no longer holds
            kept = [(k, v) for k, v in headers if k.lower() not in changes.BODY_HEADERS]
            headers = [*kept, ("content-length", str(len(raw)))]
        new = rebuilt(response, io.BytesIO(raw), called, headers)
    else:
        reply = blob(done.body, ctx.sender, scrub=ctx.run.secrets)
        ctx.run.changed(
            step, Changed(None, done.count, done.parts), reply=reply, status=done.status
        )
        new = rebuilt(response, io.BytesIO(done.body), called, list(done.headers), done.status)
    watch(ctx, step, view, extra, response, raw=chunks)
    return new


class Replay(io.RawIOBase):
    """The chunks already read, then the rest of the real reply: a body over the cap goes on to
    the agent whole this way, with nothing buffered past the cap."""

    def __init__(self, chunks: list[bytes], rest: Any) -> None:
        self.held = b"".join(chunks)
        self.rest = rest

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        if not self.held:
            self.held = self.rest.read(len(buffer), decode_content=False)
        count = min(len(buffer), len(self.held))
        buffer[:count] = self.held[:count]
        self.held = self.held[count:]
        return count

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.rest.close()
        super().close()


def rebuilt(
    real: Any,
    body: Any,
    called: dict[str, Any],
    headers: list[tuple[str, str]],
    status: int | None = None,
) -> Any:
    """A reply like the real one, with another body and the headers that go with it. The real
    one was read to its end, so it has given its connection back."""
    urllib3 = sys.modules["urllib3"]

    wanted = {
        "body": body,
        "headers": urllib3.HTTPHeaderDict(headers),
        "status": real.status if status is None else status,
        "version": getattr(real, "version", 11),
        "version_string": getattr(real, "version_string", "HTTP/1.1"),
        "preload_content": called.get("preload_content", True),
        "decode_content": called.get("decode_content", True),
        "retries": real.retries,
        "enforce_content_length": False,
        "request_method": getattr(real, "_request_method", None),
        "request_url": getattr(real, "_request_url", None),
        "pool": real._pool,
        "reason": real.reason if status is None else reason_phrase(status),
    }
    accepted = params(urllib3.HTTPResponse) or []
    kept = {k: v for k, v in wanted.items() if k in accepted}
    return urllib3.HTTPResponse(**kept)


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
    loaded = getattr(response, "_body", None)  # a reply already in memory has no stream
    if loaded is not None:
        keep(loaded)
        finish(True)
        return response
    if response.length_remaining == 0:  # HEAD, 204, 304 and an empty body: nothing will be read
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
    """Put the reply's own read calls on the instance, so each chunk is seen on its way out."""

    def ended() -> bool:
        fp = response._fp
        return fp is None or getattr(fp, "closed", False) or response.length_remaining == 0

    def broke(exc: Exception) -> None:
        extra["error"] = error_text(step.call, exc, ctx.run.secrets)
        finish(False)

    def counted(name: str) -> None:
        original = getattr(response, name)

        def read(*args: Any, **kwargs: Any) -> Any:
            try:
                data = original(*args, **kwargs)
            except Exception as exc:
                broke(exc)
                raise
            if data:
                keep(bytes(data))
            amt = args[0] if args else kwargs.get("amt")
            if not data or amt is None or ended():
                finish(True)
            return data

        setattr(response, name, read)

    counted("read")
    counted("read1")

    chunked = response.read_chunked

    def read_chunked(*args: Any, **kwargs: Any) -> Iterator[bytes]:
        try:
            for chunk in chunked(*args, **kwargs):
                keep(chunk)
                yield chunk
        except Exception as exc:
            broke(exc)
            raise
        finish(True)

    response.read_chunked = read_chunked
    close = response.close

    def closing() -> None:
        try:
            close()
        finally:
            finish(False)

    response.close = closing
