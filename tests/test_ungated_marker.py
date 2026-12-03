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
