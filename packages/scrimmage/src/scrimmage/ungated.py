"""Say when a web request goes around the gate.

Scrimmage gates httpx, httpx2, requests, urllib3, urllib.request, http.client's own request and
aiohttp: a request through one of them is decided, so it is never reported here. A request sent
by a library that drives http.client by hand, with putrequest and endheaders as xmlrpc.client
does, is not gated: it is sent for real, and nothing mocks, faults or refuses it. Neither is one
through a botocore pool, which urllib3 carries but whose method says nothing of read or write.
This module watches the one send path those clients share and writes a notice for each distinct
request, naming the library, the host and the method. It never changes a call, and it never
raises into the agent.

A client is watched when it sends, not when it is imported: importing openai or langsmith
loads these libraries without sending anything through them.
"""

import contextlib
import functools
import sys
import threading
import weakref
from collections.abc import Generator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from types import ModuleType
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from scrimmage import hooks
from scrimmage.errors import docs_url
from scrimmage.redact import redact
from scrimmage.state import carried

if TYPE_CHECKING:
    from scrimmage.state import ProcessState, RunState

KIND = "ungated"
MARK = "__scrimmage_ungated__"
# The libraries a request is named for, as a module name starts. The outermost wins: requests
# sits on urllib3, which sits on http.client. A gated client names a model call it refuses.
LIBRARIES = ("requests", "urllib3", "botocore", "urllib.request", "aiohttp")
FALLBACK = "http.client"
MAX_FRAMES = 200  # how far up the stack the library is looked for
READS = ("GET", "HEAD")
WHERE = docs_url("limits/calls") + "#web-requests-and-recorded-mocks"

_own = threading.local()


@dataclass(eq=False)
class Mark:
    """The one request a gate decided and is sending, and who sends it. It is alive while the
    send lasts: a copy of the context that outlives the send holds a dead one."""

    method: str
    raw_path: str
    query: bytes
    ends: frozenset[tuple[str, int]]  # the host and port it goes to, and a proxy's
    thread: int
    task: int | None  # the task it was decided in; a mark made outside any task binds to the
    # first task that sends the request
    live: bool = True


# Set while a request a gate decided is being sent, so the gate below it, which sees the same
# request, does not decide it again. It names the request and who sends it. Context copies
# it into a task or a thread the transport starts, and a request they send is not the one it
# names: it is decided like any other. A request the transport sends again, such as a retry
# on the same task, is the same request and is one line.
WEB_DECIDED: ContextVar[Mark | None] = carried(ContextVar("scrimmage_web_decided", default=None))
VOUCHED = "_scrimmage_vouched"  # on a connection a gate decided a request for


def sender() -> tuple[int, int | None]:
    """This thread, and the asyncio task running in it, if there is one."""
    found = getattr(sys.modules.get("asyncio"), "current_task", None)
    try:
        task = found() if found is not None else None
    except RuntimeError:  # no asyncio loop in this thread, as under trio
        task = None
    return threading.get_ident(), None if task is None else id(task)


def port_of(scheme: str, port: int | None) -> int:
    return port if port is not None else 443 if scheme == "https" else 80


@contextlib.contextmanager
def own() -> Generator[None]:
    """Scrimmage's own connection is in use in this thread, so the observer skips it."""
    before = getattr(_own, "on", False)
    _own.on = True
    try:
        yield
    finally:
        _own.on = before


@contextlib.contextmanager
def vouching(conn: Any) -> Generator[None]:
    """A gate decided the request this connection sends, so the observer leaves the connection
    alone for the send. A request hand-built on any other connection is still watched."""
    if conn is None:
        yield
        return
    before = getattr(conn, VOUCHED, False)
    with contextlib.suppress(Exception):
        setattr(conn, VOUCHED, True)
    try:
        yield
    finally:
        with contextlib.suppress(Exception):
            setattr(conn, VOUCHED, before)


@contextlib.contextmanager
def decided(view: Any, *also: tuple[str, int | None], conn: Any = None) -> Generator[None]:
    """This request, which a gate decided, is being sent. A client below it that is gated too
    leaves it alone: one request is one line. Any other request, from another task or thread
    or to another place, is decided as usual, and the mark is dead once the send ends.
    also: further places the same request is sent to, such as a proxy.
    conn: the connection it is sent on, if the gate holds it, which the observer then skips."""
    thread, task = sender()
    ends = {(view.host, port_of(view.scheme, view.port))}
    ends.update((str(h).lower().rstrip("."), port_of(view.scheme, p)) for h, p in also)
    mark = Mark(view.method, view.raw_path, bytes(view.query), frozenset(ends), thread, task)
    token = WEB_DECIDED.set(mark)
    try:
        with vouching(conn):
            yield
    finally:
        mark.live = False
        WEB_DECIDED.reset(token)


def covered(view: Any) -> bool:
    """Whether this request is the one a gate above decided and is sending."""
    mark = WEB_DECIDED.get()
    if mark is None or not mark.live:
        return False
    same = (
        mark.method == view.method
        and mark.raw_path == view.raw_path
        and mark.query == bytes(view.query)
        and (view.host, port_of(view.scheme, view.port)) in mark.ends
    )
    thread, task = sender()
    if not same or mark.thread != thread:
        return False
    if mark.task is None and task is not None:
        mark.task = task  # the first task to send it; a sibling task sends another request
    return mark.task in (None, task)


def owned() -> bool:
    """Scrimmage's own connection is in use in this thread."""
    return bool(getattr(_own, "on", False))


def library_of() -> str:
    """The outermost watched library on this thread's stack, else http.client."""
    found = FALLBACK
    try:
        frame = sys._getframe(1)  # pyright: ignore[reportPrivateUsage]
    except ValueError:
        return found
    seen = 0
    while frame is not None and seen < MAX_FRAMES:
        name = str(frame.f_globals.get("__name__", ""))
        for library in LIBRARIES:
            if name == library or name.startswith(library + "."):
                found = library
        frame = frame.f_back
        seen += 1
    return found


def message(library: str, host: str, method: str) -> str:
    said = "" if method in READS else "; a write there is not stopped by Scrimmage"
    return f"{library} sent a {method} request to {host} around the gate{said}. See {WHERE}"


def targets(run: "RunState") -> "list[RunState]":
    """The runs that hear of a request. A stand-in made for each call is never the key: code
    outside any request tells every run open, as other gates do, and a thread a run started
    but lost the context of tells that run."""
    from scrimmage.state import CLOSED, Orphan, Outside

    if isinstance(run, Outside):
        return list(run.runs)
    if isinstance(run, Orphan):
        target = run.target
        return [] if target is None or target.refused == CLOSED else [target]
    return [run]


class Observer:
    """Writes one notice for each distinct (library, host, method) of a run."""

    def __init__(self, process: "ProcessState") -> None:
        self.process = process
        self.lock = threading.Lock()
        self.seen: weakref.WeakKeyDictionary[RunState, set[tuple[str, str, str]]] = (
            weakref.WeakKeyDictionary()
        )
        self.outside: set[tuple[str, str, str]] = set()  # a request with no run to hold it

    def observe(self, library: str, host: str, method: str) -> None:
        """Only the three names are kept: never a path, a query, a header or a body."""
        try:
            host = redact(host.rpartition("@")[2])  # never a login, never a key in a name
            key = (library, host, method)
            run = self.process.current()
            group = [] if run is None else targets(run)
            text = message(library, host, method)
            if not group:  # a request with no run to hold it
                with self.lock:
                    new = key not in self.outside
                    self.outside.add(key)
                if new:
                    self.process.notice(KIND, library, text)
                return
            now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            extra: dict[str, object] = {"host": host, "method": method, "start": now}
            for target in group:
                with self.lock:
                    held = self.seen.setdefault(target, set())
                    new = key not in held
                    held.add(key)
                if new:
                    target.notice(KIND, library, text, extra=extra)
        except Exception:  # watching must never break the agent's request
            return


def patch_http_client(module: ModuleType, observer: Observer) -> None:
    """HTTPConnection.putrequest: the call http.client, urllib3 and so requests all make."""
    cls = getattr(module, "HTTPConnection", None)
    original = getattr(cls, "putrequest", None)
    if cls is None or original is None or getattr(original, MARK, False):
        return

    @functools.wraps(original)
    def putrequest(self: Any, *args: Any, **kwargs: Any) -> Any:
        if not getattr(_own, "on", False):
            with contextlib.suppress(Exception):
                method = str(args[0] if args else kwargs.get("method", ""))
                if not getattr(self, VOUCHED, False):
                    observer.observe(library_of(), target_of(self, args, kwargs), method.upper())
        return original(self, *args, **kwargs)

    setattr(putrequest, MARK, True)
    cls.putrequest = putrequest


def target_of(conn: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    """The host the request is for: behind a proxy, the target and not the proxy. A tunnel
    (HTTPS through CONNECT) names it, and so does the absolute URL a forwarding proxy gets."""
    tunnel = getattr(conn, "_tunnel_host", None)
    if tunnel:
        return str(tunnel)
    url = str(args[1] if len(args) > 1 else kwargs.get("url", ""))
    if url.startswith(("http://", "https://")):
        return urlsplit(url).hostname or ""
    return str(getattr(conn, "host", ""))


def install(process: "ProcessState") -> Observer:
    observer = Observer(process)
    hooks.on_import("http.client", lambda module: patch_http_client(module, observer))
    return observer
