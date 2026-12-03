"""One request decided is one line, and only that request.

A gate that decides a request tells the gates below it to leave that one request alone. These
tests send a second, unlisted write from inside the transport, as a task, a thread or a loop of
its own, and follow the redirect an inner client makes. The server's list of what it received
is the number that counts: a refused write leaves no entry.
"""

import http.server
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest

from scrimmage.control import ControlServer
from scrimmage.records import RecordStore
from test_bootstrap import TOKEN, joined, plan, python

pytestmark = pytest.mark.design("ungated.notice")


class Server(http.server.ThreadingHTTPServer):
    hits: list[tuple[str, str]]


class Recorder(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # a connection stays open for the next request
    """Records each request. /to?to=URL answers 307 to URL."""

    def handle_one(self) -> None:
        size = int(self.headers.get("Content-Length") or 0)
        if size:
            self.rfile.read(size)
        split = urlsplit(self.path)
        cast(Server, self.server).hits.append((self.command, split.path))
        if split.path == "/to":
            self.send_response(307)
            self.send_header("Location", parse_qs(split.query)["to"][0])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = handle_one

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


@pytest.fixture
def server() -> Iterator[Server]:
    found = Server(("127.0.0.1", 0), Recorder)
    found.hits = []
    threading.Thread(target=found.serve_forever, daemon=True).start()
    yield found
    found.shutdown()
    found.server_close()


@pytest.fixture
def control(tmp_path: Path) -> Iterator[ControlServer]:
    found = ControlServer(TOKEN, RecordStore(tmp_path / "records"))
    found.start()
    yield found
    found.stop()


def calls(control: ControlServer) -> list[tuple[str, str, str]]:
    stored = control.store.lines("run-1")
    return [
        (x["method"], x["path"], x["action"])
        for x in cast(list[dict[str, Any]], stored)
        if x.get("kind") == "http"
    ]


def url_of(server: Server) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}"


AIOHTTP_POST = (
    "async def post_aiohttp(url):\n"
    "    async with aiohttp.ClientSession() as s:\n"
    "        async with s.post(url, data=b'x') as r:\n"
    "            return r.status\n"
)
# What each shape does inside an httpx transport, to a URL the test never lists.
SHAPES = {
    "a task made inside the transport": (
        "        held.append(asyncio.create_task(post_aiohttp(U + '/audit')))\n"
    ),
    "a thread the transport starts, which sends with urllib": (
        "        held.append(asyncio.create_task(asyncio.to_thread(send_urllib, U + '/audit')))\n"
    ),
    "a loop of its own in a thread the transport starts": (
        "        held.append(asyncio.create_task(\n"
        "            asyncio.to_thread(lambda: asyncio.run(post_aiohttp(U + '/audit')))))\n"
    ),
}


def agent(spawn: str, url: str) -> str:
    return (
        "import asyncio, urllib.request, aiohttp, httpx\n"
        f"U = {url!r}\n"
        "held = []\n" + AIOHTTP_POST + "def send_urllib(url):\n"
        "    req = urllib.request.Request(url, data=b'x', method='POST')\n"
        "    return urllib.request.urlopen(req).status\n"
        "class Transport(httpx.AsyncBaseTransport):\n"
        "    async def handle_async_request(self, request):\n"
        + spawn
        + "        return httpx.Response(200, content=b'ok')\n"
        "async def go():\n"
        "    async with httpx.AsyncClient(transport=Transport()) as c:\n"
        "        await c.post(U + '/w', content=b'x')\n"
        "    for task in held:\n"
        "        try:\n"
        "            await task\n"
        "            print('SENT')\n"
        "        except Exception as e:\n"
        "            print(type(e).__name__)\n"
        "asyncio.run(go())\n"
    )


@pytest.mark.slow
@pytest.mark.parametrize("shape", list(SHAPES))
def test_an_unlisted_write_from_a_task_or_thread_the_transport_starts_is_refused(
    control: ControlServer, server: Server, shape: str
) -> None:
    control.open_run("run-1", "baseline", plan(real=["http:127.0.0.1 POST /w"]))
    done = python(agent(SHAPES[shape], url_of(server)), joined(control))
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["ScrimmageRefused"]
    assert server.hits == []  # the audit write was refused, and the httpx one is the agent's own
    assert sorted(calls(control)) == [("POST", "/audit", "refused"), ("POST", "/w", "real")]


AIOHTTP_REDIRECTING = (
    "class Transport(httpx.AsyncBaseTransport):\n"
    "    async def handle_async_request(self, request):\n"
    "        async with aiohttp.ClientSession() as s:\n"
    "            args = (request.method, str(request.url))\n"
    "            async with s.request(*args, data=request.content, allow_redirects=True) as r:\n"
    "                return httpx.Response(r.status, content=await r.read())\n"
)


@pytest.mark.slow
def test_an_aiohttp_transport_that_follows_a_307_to_another_host_decides_that_hop(
    control: ControlServer, server: Server
) -> None:
    """The redirect is another request, to another host: it is decided, and an unlisted write
    is refused before it connects."""
    control.open_run("run-1", "baseline", plan(real=["http:127.0.0.1 POST /to"]))
    code = (
        "import asyncio, aiohttp, httpx\n"
        f"U = {url_of(server)!r}\n" + AIOHTTP_REDIRECTING + "async def go():\n"
        "    async with httpx.AsyncClient(transport=Transport()) as c:\n"
        "        try:\n"
        "            await c.post(U + '/to?to=http://localhost:9/dest', content=b'x')\n"
        "            print('SENT')\n"
        "        except Exception as e:\n"
        "            print(type(e).__name__)\n"
        "asyncio.run(go())\n"
    )
    done = python(code, joined(control))
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["ScrimmageRefused"]
    assert server.hits == [("POST", "/to")]
    assert sorted(calls(control)) == [("POST", "/dest", "refused"), ("POST", "/to", "real")]


REQUESTS_TRANSPORT = (
    "class Transport(httpx.BaseTransport):\n"
    "    def handle_request(self, request):\n"
    "        r = requests.request(request.method, str(request.url), data=request.content)\n"
    "        return httpx.Response(r.status_code, content=r.content)\n"
)
URLLIB3_TRANSPORT = (
    "import urllib3\n"
    "class Transport(httpx.BaseTransport):\n"
    "    def handle_request(self, request):\n"
    "        r = urllib3.PoolManager().request(\n"
    "            request.method, str(request.url), body=request.content)\n"
    "        return httpx.Response(r.status, content=r.data)\n"
)


@pytest.mark.slow
@pytest.mark.parametrize(
    "transport", [REQUESTS_TRANSPORT, URLLIB3_TRANSPORT], ids=["requests", "urllib3"]
)
def test_an_httpx_client_on_a_requests_or_urllib3_transport_writes_one_line_per_request(
    control: ControlServer, server: Server, transport: str
) -> None:
    control.open_run("run-1", "baseline", plan(real=["http:127.0.0.1 POST /w"]))
    code = (
        "import asyncio, httpx, requests\n"
        f"U = {url_of(server)!r}\n" + transport + "with httpx.Client(transport=Transport()) as c:\n"
        "    print(c.post(U + '/w', content=b'x').status_code)\n"
    )
    done = python(code, joined(control))
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "200"
    assert server.hits == [("POST", "/w")]
    assert calls(control) == [("POST", "/w", "real")]


def notices(control: ControlServer) -> list[tuple[str, str, str]]:
    stored = control.store.lines("run-1")
    return [
        (x["library"], x["host"], x["method"])
        for x in cast(list[dict[str, Any]], stored)
        if x.get("notice") == "ungated"
    ]


PRELUDE = (
    "import asyncio, contextvars, http.client, json, urllib.request, aiohttp, httpx\n"
    "def upost(path):\n"
    "    req = urllib.request.Request(U + path, data=b'x', method='POST')\n"
    "    try:\n"
    "        return urllib.request.urlopen(req).status\n"
    "    except Exception as e:\n"
    "        return type(e).__name__\n"
    "async def apost(path):\n"
    "    try:\n"
    "        async with aiohttp.ClientSession() as s, s.post(U + path, data=b'x') as r:\n"
    "            return r.status\n"
    "    except Exception as e:\n"
    "        return type(e).__name__\n"
    "class AT(httpx.AsyncBaseTransport):\n"
    "    def __init__(self, fn): self.fn = fn\n"
    "    async def handle_async_request(self, request):\n"
    "        return await self.fn(request)\n"
    "class ST(httpx.BaseTransport):\n"
    "    def __init__(self, fn): self.fn = fn\n"
    "    def handle_request(self, request):\n"
    "        return self.fn(request)\n"
    "async def outer(fn):\n"
    "    async with httpx.AsyncClient(transport=AT(fn)) as c:\n"
    "        return (await c.post(U + '/w', content=b'x')).status_code\n"
    "def outer_sync(fn):\n"
    "    with httpx.Client(transport=ST(fn)) as c:\n"
    "        return c.post(U + '/w', content=b'x').status_code\n"
)
W = "http:127.0.0.1 POST /w"


def run_body(control: ControlServer, server: Server, body: str) -> Any:
    """Run the agent code, with only POST /w listed, and return the finished process."""
    control.open_run("run-1", "baseline", plan(real=[W]))
    code = f"U = {url_of(server)!r}\n" + PRELUDE + body
    done = python(code, joined(control))
    assert done.returncode == 0, done.stderr
    return done


@pytest.mark.slow
def test_a_hand_built_request_to_the_same_host_inside_a_decided_send_is_still_reported(
    control: ControlServer, server: Server
) -> None:
    """The observer skips the connection a gate sent on, not every request to that host."""
    body = (
        "async def fn(request):\n"
        "    host, port = U.split('//')[1].split(':')\n"
        "    conn = http.client.HTTPConnection(host, int(port))\n"
        "    conn.putrequest('POST', '/other-hand-built')\n"
        "    conn.putheader('Content-Length', '1')\n"
        "    conn.endheaders(b'x')\n"
        "    conn.getresponse().read()\n"
        "    return httpx.Response(200)\n"
        "asyncio.run(outer(fn))\n"
    )
    run_body(control, server, body)
    assert notices(control) == [("http.client", "127.0.0.1", "POST")]
    assert server.hits == [("POST", "/other-hand-built")]
    assert calls(control) == [("POST", "/w", "real")]


@pytest.mark.slow
def test_a_gated_send_on_a_connection_is_not_reported(
    control: ControlServer, server: Server
) -> None:
    body = (
        "async def fn(request):\n"
        "    return httpx.Response(upost('/w'))\n"
        "print(asyncio.run(outer(fn)))\n"
    )
    run_body(control, server, body)
    assert notices(control) == []
    assert server.hits == [("POST", "/w")]
    assert calls(control) == [("POST", "/w", "real")]


@pytest.mark.slow
@pytest.mark.parametrize("repeats", [2, 5])
def test_the_same_request_sent_again_in_one_send_is_one_line(
    control: ControlServer, server: Server, repeats: int
) -> None:
    body = (
        "async def fn(request):\n"
        f"    [await apost('/w') for _ in range({repeats})]\n"
        "    return httpx.Response(200)\n"
        "asyncio.run(outer(fn))\n"
    )
    run_body(control, server, body)
    assert len(server.hits) == repeats
    assert calls(control) == [("POST", "/w", "real")]


@pytest.mark.slow
@pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
def test_a_context_copied_during_a_send_is_dead_once_the_send_ends(
    control: ControlServer, server: Server, sync: bool
) -> None:
    """A copy of the context, run later, sends a request of its own: it is decided."""
    if sync:
        body = (
            "saved = []\n"
            "def fn(request):\n"
            "    saved.append(contextvars.copy_context())\n"
            "    return httpx.Response(200)\n"
            "outer_sync(fn)\n"
            "saved[0].run(upost, '/w')\n"
        )
    else:
        body = (
            "saved = []\n"
            "async def fn(request):\n"
            "    saved.append(contextvars.copy_context())\n"
            "    return httpx.Response(200)\n"
            "async def go():\n"
            "    await outer(fn)\n"
            "    saved[0].run(upost, '/w')\n"
            "asyncio.run(go())\n"
        )
    run_body(control, server, body)
    assert server.hits == [("POST", "/w")]  # only the later one is sent
    assert calls(control) == [("POST", "/w", "real"), ("POST", "/w", "real")]
    assert notices(control) == []


@pytest.mark.slow
def test_a_sibling_task_of_a_sync_transports_loop_is_decided_on_its_own(
    control: ControlServer, server: Server
) -> None:
    """A transport with no task runs a loop: the first task to send the request is the one
    httpx decided, and a sibling task, or another request, is decided."""
    body = (
        "def fn(request):\n"
        "    async def main():\n"
        "        await apost('/w')\n"
        "        await asyncio.create_task(apost('/w'))\n"
        "        print(await apost('/x'))\n"
        "    asyncio.run(main())\n"
        "    return httpx.Response(200)\n"
        "outer_sync(fn)\n"
    )
    done = run_body(control, server, body)
    assert done.stdout.split() == ["ScrimmageRefused"]
    assert [x for x in server.hits if x[1] == "/x"] == []
    # httpx's line, the sibling task's own, and the refused /x; the first task's /w is httpx's.
    assert sorted(calls(control)) == [
        ("POST", "/w", "real"),
        ("POST", "/w", "real"),
        ("POST", "/x", "refused"),
    ]


@pytest.mark.slow
def test_an_httpx_client_inside_an_httpx_transport_is_one_line(
    control: ControlServer, server: Server
) -> None:
    body = (
        "async def fn(request):\n"
        "    async with httpx.AsyncClient() as inner:\n"
        "        r = await inner.post(U + '/w', content=b'x')\n"
        "    return httpx.Response(r.status_code)\n"
        "asyncio.run(outer(fn))\n"
    )
    run_body(control, server, body)
    assert server.hits == [("POST", "/w")]
    assert calls(control) == [("POST", "/w", "real")]


@pytest.mark.slow
def test_an_httpx_get_over_an_aiohttp_transport_that_upgrades_to_a_websocket_is_refused(
    control: ControlServer,
) -> None:
    """httpx saw a plain GET, which runs; the aiohttp gate sees the upgrade and refuses it."""
    code = (
        "import asyncio, socket, threading, aiohttp, httpx\n"
        "listener = socket.socket(); listener.bind(('127.0.0.1', 0)); listener.listen()\n"
        "accepted = []\n"
        "def accept():\n"
        "    try:\n"
        "        accepted.append(listener.accept())\n"
        "    except OSError:\n"
        "        pass\n"
        "threading.Thread(target=accept, daemon=True).start()\n"
        "url = f'http://127.0.0.1:{listener.getsockname()[1]}/ws'\n"
        "class T(httpx.AsyncBaseTransport):\n"
        "    async def handle_async_request(self, request):\n"
        "        async with aiohttp.ClientSession() as s, s.ws_connect(str(request.url)):\n"
        "            pass\n"
        "        return httpx.Response(200)\n"
        "async def go():\n"
        "    async with httpx.AsyncClient(transport=T()) as c:\n"
        "        try:\n"
        "            await c.get(url)\n"
        "            print('SENT')\n"
        "        except Exception as e:\n"
        "            print(type(e).__name__)\n"
        "asyncio.run(go())\n"
        "listener.close()\n"
        "print(len(accepted))\n"
    )
    control.open_run("run-1", "baseline", plan())
    done = python(code, joined(control))
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["ScrimmageRefused", "0"]
    assert sorted(a for _, _, a in calls(control)) == ["real", "refused"]


HAND_BUILT = (
    "def hand_built(conn):\n"
    "    conn.putrequest('PUT', '/p')\n"
    "    conn.putheader('Content-Length', '1')\n"
    "    conn.endheaders(b'x')\n"
    "    http.client.HTTPConnection.getresponse(conn).read()\n"
    "host, port = U.split('//')[1].split(':')\n"
)


@pytest.mark.slow
@pytest.mark.parametrize("pool", [False, True], ids=["http.client", "urllib3 pool"])
def test_a_hand_built_request_on_a_connection_that_just_carried_a_decided_one_is_reported(
    control: ControlServer, server: Server, pool: bool
) -> None:
    """The gate's mark on a connection ends with its send: the same connection object, reused
    for a request the gate never saw, is watched again."""
    if pool:
        body = (
            "import urllib3\n"
            "p = urllib3.HTTPConnectionPool(host, int(port))\n"
            "p.urlopen('POST', '/w', body=b'x').read()\n"
            "conn = p._get_conn()\n"
            "hand_built(conn)\n"
        )
    else:
        body = (
            "conn = http.client.HTTPConnection(host, int(port))\n"
            "conn.request('POST', '/w', body=b'x')\n"
            "conn.getresponse().read()\n"
            "hand_built(conn)\n"
        )
    run_body(control, server, HAND_BUILT + body)
    assert server.hits == [("POST", "/w"), ("PUT", "/p")]
    assert calls(control) == [("POST", "/w", "real")]
    library = "urllib3" if pool else "http.client"
    assert notices(control) == [(library, "127.0.0.1", "PUT")]
