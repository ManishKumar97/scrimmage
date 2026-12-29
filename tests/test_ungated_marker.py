"""One request is one line in the record, even when it passes through two gated clients.

An httpx client can send through another client, such as aiohttp. Scrimmage gates both, so the
first gate marks the request and the second leaves it alone. The mark must cover that one request
only. Any other request is gated as usual, or reported when it goes around the gate.
"""

import http.server
import subprocess
import textwrap
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from scrimmage.control import ControlServer
from scrimmage.records import RecordStore
from test_bootstrap import TOKEN, joined, plan, python

pytestmark = pytest.mark.slow


class WebServer(http.server.ThreadingHTTPServer):
    """Keeps the method and path of each request that reached it."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.port = self.server_address[1]
        self.received: list[tuple[str, str]] = []


class Handler(http.server.BaseHTTPRequestHandler):
    def reply(self) -> None:
        server = cast(WebServer, self.server)
        server.received.append((self.command, self.path))
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/redirect":
            self.send_response(307)
            self.send_header("Location", f"http://localhost:{server.port}/moved")
        else:
            self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    do_GET = do_POST = do_PUT = do_DELETE = reply

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


@pytest.fixture
def server() -> Iterator[WebServer]:
    with WebServer() as web_server:
        threading.Thread(target=web_server.serve_forever, daemon=True).start()
        yield web_server
        web_server.shutdown()


@pytest.fixture
def control(tmp_path: Path) -> Iterator[ControlServer]:
    control_server = ControlServer(TOKEN, RecordStore(tmp_path / "records"))
    control_server.start()
    yield control_server
    control_server.stop()


# The agent code of each test follows this. A test passes a function that stands in for the
# transport of an httpx client, so what it sends is sent while httpx sends POST /w.
AGENT_START = """
import asyncio, contextvars, http.client, os, threading, urllib.request
import aiohttp, httpx, urllib3

PORT = int(os.environ["PORT"])
URL = f"http://127.0.0.1:{PORT}"

def post_with_httpx(transport, path="/w"):
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        client.post(URL + path)

async def post_with_async_httpx(transport, path="/w"):
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        await client.post(URL + path)

def send_with_urllib(url, method="POST"):
    urllib.request.urlopen(urllib.request.Request(url, method=method)).read()

async def post_with_aiohttp(url):
    async with aiohttp.ClientSession() as session:
        async with session.post(url):
            pass  # the reply is never read, and the request must still be one line
"""


def run_agent(
    control: ControlServer, server: WebServer, code: str, allowed: tuple[str, ...]
) -> subprocess.CompletedProcess[str]:
    control.open_run("run-1", "baseline", plan(real=list(allowed)))
    env = joined(control, PORT=str(server.port))
    return python(AGENT_START + textwrap.dedent(code), env)


def read_calls(control: ControlServer) -> list[tuple[str, str, str]]:
    """The web requests that Scrimmage gated."""
    lines: list[dict[str, Any]] = [*control.store.lines("run-1")]
    return [(x["method"], x["path"], x["action"]) for x in lines if x.get("kind") == "http"]


def read_notices(control: ControlServer) -> list[tuple[str, str]]:
    """The web requests that went around the gate."""
    lines: list[dict[str, Any]] = [*control.store.lines("run-1")]
    return [(x["library"], x["method"]) for x in lines if x.get("notice") == "ungated"]


def test_a_request_httpx_sends_through_another_gated_client_is_one_line(
    control: ControlServer, server: WebServer
) -> None:
    code = """
        async def transport(request):
            await post_with_aiohttp(URL + "/w")
            async with httpx.AsyncClient() as client:
                await client.post(URL + "/w")
            httpx.post(URL + "/w")
            urllib3.PoolManager().request("POST", URL + "/w")
            send_with_urllib(URL + "/w")
            return httpx.Response(200)

        asyncio.run(post_with_async_httpx(transport))
    """
    result = run_agent(control, server, code, ("http:127.0.0.1 POST /w",))
    assert result.returncode == 0, result.stderr
    assert server.received == [("POST", "/w")] * 5
    assert read_calls(control) == [("POST", "/w", "real")]
    assert read_notices(control) == []


def test_a_different_request_sent_inside_a_marked_one_is_gated(
    control: ControlServer, server: WebServer
) -> None:
    code = """
        def transport(request):
            send_with_urllib(URL + "/w?page=2")
            send_with_urllib(URL + "/other")
            send_with_urllib(URL + "/w", method="PUT")
            send_with_urllib(f"http://localhost:{PORT}/w")
            send_with_urllib(URL + "/w", method="DELETE")

        post_with_httpx(transport)
    """
    allowed = (
        "http:127.0.0.1 POST /w",
        "http:127.0.0.1 POST /other",
        "http:127.0.0.1 PUT /w",
        "http:localhost POST /w",
    )
    result = run_agent(control, server, code, allowed)
    assert "ScrimmageRefused" in result.stderr
    assert server.received == [
        ("POST", "/w?page=2"),
        ("POST", "/other"),
        ("PUT", "/w"),
        ("POST", "/w"),
    ]
    assert sorted(read_calls(control)) == [
        ("DELETE", "/w", "refused"),
        ("POST", "/other", "real"),
        ("POST", "/w", "real"),  # from httpx
        ("POST", "/w", "real"),  # with a query
        ("POST", "/w", "real"),  # to localhost
        ("PUT", "/w", "real"),
    ]


def test_the_same_request_from_another_task_or_thread_is_a_line_of_its_own(
    control: ControlServer, server: WebServer
) -> None:
    code = """
        async def start_a_task(request):
            await asyncio.create_task(post_with_aiohttp(URL + "/w"))
            return httpx.Response(200)

        def start_a_thread(request):
            context = contextvars.copy_context()
            thread = threading.Thread(target=context.run, args=(send_with_urllib, URL + "/w"))
            thread.start()
            thread.join()
            return httpx.Response(200)

        asyncio.run(post_with_async_httpx(start_a_task))
        post_with_httpx(start_a_thread)
    """
    result = run_agent(control, server, code, ("http:127.0.0.1 POST /w",))
    assert result.returncode == 0, result.stderr
    assert server.received == [("POST", "/w")] * 2
    assert read_calls(control) == [("POST", "/w", "real")] * 4


def test_when_a_sync_transport_starts_a_loop_only_its_first_task_sends_the_marked_request(
    control: ControlServer, server: WebServer
) -> None:
    code = """
        async def send_twice():
            await post_with_aiohttp(URL + "/w")
            await asyncio.create_task(post_with_aiohttp(URL + "/w"))

        def transport(request):
            asyncio.run(send_twice())
            return httpx.Response(200)

        post_with_httpx(transport)
    """
    result = run_agent(control, server, code, ("http:127.0.0.1 POST /w",))
    assert result.returncode == 0, result.stderr
    assert server.received == [("POST", "/w")] * 2
    assert read_calls(control) == [("POST", "/w", "real")] * 2


def test_the_mark_ends_when_the_request_ends(control: ControlServer, server: WebServer) -> None:
    """Background work can keep a copy of the context, which still holds the old mark."""
    code = """
        copies = []

        def transport(request):
            copies.append(contextvars.copy_context())
            return httpx.Response(200)

        post_with_httpx(transport)
        copies[0].run(send_with_urllib, URL + "/w")
    """
    result = run_agent(control, server, code, ("http:127.0.0.1 POST /w",))
    assert result.returncode == 0, result.stderr
    assert server.received == [("POST", "/w")]
    assert read_calls(control) == [("POST", "/w", "real")] * 2


def test_a_redirect_that_aiohttp_follows_to_another_host_is_refused(
    control: ControlServer, server: WebServer
) -> None:
    code = """
        async def transport(request):
            await post_with_aiohttp(URL + "/redirect")

        asyncio.run(post_with_async_httpx(transport, "/redirect"))
    """
    result = run_agent(control, server, code, ("http:127.0.0.1 POST /redirect",))
    assert "ScrimmageRefused" in result.stderr
    assert server.received == [("POST", "/redirect")]
    assert sorted(read_calls(control)) == [
        ("POST", "/moved", "refused"),
        ("POST", "/redirect", "real"),
    ]


def test_a_get_that_aiohttp_turns_into_a_websocket_is_refused(
    control: ControlServer, server: WebServer
) -> None:
    """The httpx gate allowed a plain read. What is sent on a WebSocket is not gated."""
    code = """
        async def transport(request):
            async with aiohttp.ClientSession() as session:
                await session.ws_connect(URL + "/ws")

        async def main():
            async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
                await client.get(URL + "/ws")

        asyncio.run(main())
    """
    result = run_agent(control, server, code, ())
    assert "ScrimmageRefused" in result.stderr
    assert server.received == []
    assert sorted(read_calls(control)) == [("GET", "/ws", "real"), ("GET", "/ws", "refused")]


def test_an_ungated_request_inside_a_marked_one_is_reported(
    control: ControlServer, server: WebServer
) -> None:
    code = """
        def transport(request):
            conn = http.client.HTTPConnection("127.0.0.1", PORT)
            conn.putrequest("POST", "/w")
            conn.endheaders()
            conn.getresponse().read()
            return httpx.Response(200)

        post_with_httpx(transport)
    """
    result = run_agent(control, server, code, ("http:127.0.0.1 POST /w",))
    assert result.returncode == 0, result.stderr
    assert server.received == [("POST", "/w")]
    assert read_calls(control) == [("POST", "/w", "real")]
    assert read_notices(control) == [("http.client", "POST")]


def test_an_ungated_request_on_a_connection_that_just_sent_a_gated_one_is_reported(
    control: ControlServer, server: WebServer
) -> None:
    code = """
        def send_ungated(conn):
            conn.putrequest("PUT", "/ungated")
            conn.endheaders()
            http.client.HTTPConnection.getresponse(conn).read()

        conn = http.client.HTTPConnection("127.0.0.1", PORT)
        conn.request("POST", "/w")
        conn.getresponse().read()
        send_ungated(conn)

        pool = urllib3.HTTPConnectionPool("127.0.0.1", PORT)
        pool.request("POST", "/w")
        send_ungated(pool._get_conn())
    """
    result = run_agent(control, server, code, ("http:127.0.0.1 POST /w",))
    assert result.returncode == 0, result.stderr
    assert server.received == [("POST", "/w"), ("PUT", "/ungated")] * 2
    assert read_calls(control) == [("POST", "/w", "real")] * 2
    assert read_notices(control) == [("http.client", "PUT"), ("urllib3", "PUT")]
