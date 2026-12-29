"""A web request Scrimmage did not gate leaves a notice in the record.

Scrimmage gates the usual web clients. A request built by hand with putrequest, or sent through
a botocore pool, goes around the gate, so nothing faults it or stops it.
"""

import http.server
import json
import subprocess
import textwrap
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scrimmage.control import ControlServer
from scrimmage.records import RecordStore
from test_bootstrap import TOKEN, joined, plan, python

pytestmark = pytest.mark.slow

SECRET = "tok_5ecret_value"
API_KEY = "sk-proj-ABCDEFGHIJKLMNOPQRSTUVWX0123456789abcd"


class Echo(http.server.BaseHTTPRequestHandler):
    """Answers with the method and the body it got. It also stands in for a proxy."""

    def reply(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"{self.command} {body.decode()}".encode())

    do_GET = do_POST = do_DELETE = reply

    def do_CONNECT(self) -> None:
        self.send_response(200)
        self.end_headers()
        self.close_connection = False  # the tunneled request comes on the same connection

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


@pytest.fixture
def port() -> Iterator[int]:
    """The port of a local web server."""
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Echo) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server.server_address[1]
        server.shutdown()


@pytest.fixture
def control(tmp_path: Path) -> Iterator[ControlServer]:
    server = ControlServer(TOKEN, RecordStore(tmp_path / "records"))
    server.start()
    yield server
    server.stop()


def run_agent(
    control: ControlServer, code: str, allowed_writes: tuple[str, ...] = (), **env: str
) -> subprocess.CompletedProcess[str]:
    """Run the code as an agent. The record holds the code, so a secret must come through env."""
    control.open_run("run-1", "baseline", plan(real=list(allowed_writes)))
    return python(textwrap.dedent(code), joined(control, **env))


def read_notices(control: ControlServer) -> list[dict[str, Any]]:
    return [line for line in control.store.lines("run-1") if line.get("notice") == "ungated"]


def read_calls(control: ControlServer) -> list[dict[str, Any]]:
    """The web requests that Scrimmage gated."""
    return [line for line in control.store.lines("run-1") if line.get("kind") == "http"]


@pytest.mark.parametrize(
    ("module", "library"), [("http.client", "http.client"), ("urllib3.connection", "urllib3")]
)
def test_a_request_through_an_ungated_client_writes_one_notice(
    control: ControlServer, port: int, module: str, library: str
) -> None:
    code = f"""
        import os
        from {module} import HTTPConnection
        conn = HTTPConnection("127.0.0.1", {port})
        conn.putrequest("POST", os.environ["PATH_AND_QUERY"])
        conn.putheader("Content-Length", "1")
        conn.endheaders(b"x")
        print(conn.sock.makefile().read())
    """
    result = run_agent(control, code, PATH_AND_QUERY=f"/pay?token={SECRET}")
    assert result.returncode == 0, result.stderr
    assert "POST x" in result.stdout  # the write reached the server unchanged

    [notice] = read_notices(control)
    assert (notice["library"], notice["host"], notice["method"]) == (library, "127.0.0.1", "POST")
    assert "around the gate; a write there is not stopped by Scrimmage" in notice["message"]
    assert read_calls(control) == []

    record = json.dumps(control.store.lines("run-1"))
    assert SECRET not in record
    assert "/pay" not in record


@pytest.mark.parametrize(
    ("host", "secret", "host_in_notice"),
    [
        ("user:pw5ecret@shop.invalid", "pw5ecret", "shop.invalid"),
        (f"{API_KEY}.invalid", API_KEY, "[secret removed].invalid"),
    ],
    ids=["login", "api key"],
)
def test_a_secret_in_the_host_never_reaches_the_record(
    control: ControlServer, host: str, secret: str, host_in_notice: str
) -> None:
    code = """
        import http.client, os
        conn = http.client.HTTPConnection(os.environ["HOST"], 80)
        conn.putrequest("GET", "/")
        try:
            conn.endheaders()
        except OSError:
            pass  # the host does not exist
    """
    result = run_agent(control, code, HOST=host)
    assert result.returncode == 0, result.stderr
    [notice] = read_notices(control)
    assert notice["host"] == host_in_notice
    assert secret not in json.dumps(control.store.lines("run-1"))


def test_repeated_requests_write_one_notice_for_each_method(
    control: ControlServer, port: int
) -> None:
    code = f"""
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", {port})
        for method in ["GET", "GET", "POST"]:
            conn.putrequest(method, "/")
            conn.endheaders()
            conn.getresponse().read()
    """
    result = run_agent(control, code)
    assert result.returncode == 0, result.stderr
    get_notice, post_notice = read_notices(control)
    assert (get_notice["method"], post_notice["method"]) == ("GET", "POST")
    assert "around the gate" in get_notice["message"]
    assert "write" not in get_notice["message"]


def test_an_ungated_request_right_after_a_gated_one_is_still_reported(
    control: ControlServer, port: int
) -> None:
    code = f"""
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", {port})
        conn.request("GET", "/gated")
        conn.getresponse().read()
        conn.putrequest("POST", "/ungated")
        conn.endheaders()
        conn.getresponse().read()
    """
    result = run_agent(control, code)
    assert result.returncode == 0, result.stderr
    assert [call["path"] for call in read_calls(control)] == ["/gated"]
    assert [notice["method"] for notice in read_notices(control)] == ["POST"]


def test_behind_a_proxy_the_notice_names_the_target_and_not_the_proxy(
    control: ControlServer, port: int
) -> None:
    code = f"""
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", {port})
        conn.putrequest("POST", "http://forwarded.invalid/x")
        conn.endheaders()
        conn.getresponse().read()

        conn = http.client.HTTPConnection("127.0.0.1", {port})
        conn.set_tunnel("tunneled.invalid", 80)
        conn.putrequest("POST", "/x")
        conn.endheaders()
        conn.getresponse().read()
    """
    result = run_agent(control, code)
    assert result.returncode == 0, result.stderr
    hosts = [notice["host"] for notice in read_notices(control)]
    assert hosts == ["forwarded.invalid", "tunneled.invalid"]


def test_a_request_still_works_when_scrimmage_fails_to_write_the_notice(
    control: ControlServer, port: int
) -> None:
    code = f"""
        import http.client
        from scrimmage import ungated
        ungated.message = None  # calling it now fails
        conn = http.client.HTTPConnection("127.0.0.1", {port})
        conn.putrequest("POST", "/")
        conn.endheaders()
        print(conn.getresponse().read())
    """
    result = run_agent(control, code)
    assert result.returncode == 0, result.stderr
    assert "POST" in result.stdout
    assert read_notices(control) == []


def test_one_request_through_each_of_seven_gated_clients_is_one_decided_line_and_no_notice(
    control: ControlServer, port: int
) -> None:
    code = f"""
        import asyncio, http.client, urllib.request
        import aiohttp, httpx, httpx2, requests, urllib3
        url = "http://127.0.0.1:{port}"
        httpx.post(url + "/httpx")
        httpx2.post(url + "/httpx2")
        requests.post(url + "/requests")
        urllib3.PoolManager().request("POST", url + "/urllib3")
        urllib.request.urlopen(url + "/urllib", data=b"x").read()
        conn = http.client.HTTPConnection("127.0.0.1", {port})
        conn.request("POST", "/http.client")
        conn.getresponse().read()

        async def use_aiohttp():
            async with aiohttp.ClientSession() as session:
                async with session.post(url + "/aiohttp") as response:
                    await response.read()

        asyncio.run(use_aiohttp())
    """
    paths = ["/httpx", "/httpx2", "/requests", "/urllib3", "/urllib", "/http.client", "/aiohttp"]
    allowed_writes = tuple(f"http:127.0.0.1 POST {path}" for path in paths)
    result = run_agent(control, code, allowed_writes)
    assert result.returncode == 0, result.stderr
    assert read_notices(control) == []
    assert [(call["path"], call["action"]) for call in read_calls(control)] == [
        (path, "real") for path in paths
    ]


def test_an_httpx_client_on_an_aiohttp_transport_is_one_decided_line(
    control: ControlServer, port: int
) -> None:
    """The aiohttp client of the openai SDK works this way. Both libraries are gated."""
    code = f"""
        import asyncio, aiohttp, httpx

        class Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                async with aiohttp.ClientSession() as session:
                    async with session.request(request.method, str(request.url)) as response:
                        return httpx.Response(response.status, content=await response.read())

        async def main():
            async with httpx.AsyncClient(transport=Transport()) as client:
                print((await client.post("http://127.0.0.1:{port}/w")).status_code)

        asyncio.run(main())
    """
    result = run_agent(control, code, ("http:127.0.0.1 POST /w",))
    assert result.returncode == 0, result.stderr
    assert result.stdout == "200\n"
    assert read_notices(control) == []
    assert [(call["method"], call["action"]) for call in read_calls(control)] == [("POST", "real")]


URLLIB_DELETE = """
    import os, urllib.request
    urllib.request.urlopen(urllib.request.Request(os.environ["URL"], method="DELETE"))
"""
AIOHTTP_DELETE = """
    import aiohttp, asyncio, os

    async def main():
        async with aiohttp.ClientSession() as session:
            await session.delete(os.environ["URL"])

    asyncio.run(main())
"""


@pytest.mark.parametrize("code", [URLLIB_DELETE, AIOHTTP_DELETE], ids=["urllib", "aiohttp"])
def test_a_write_the_test_does_not_allow_is_refused_and_not_reported_as_ungated(
    control: ControlServer, port: int, code: str
) -> None:
    result = run_agent(control, code, URL=f"http://127.0.0.1:{port}/w")
    assert result.returncode != 0
    assert "ScrimmageRefused" in result.stderr
    assert read_notices(control) == []
    [call] = read_calls(control)
    assert (call["method"], call["action"], call["reason"]) == ("DELETE", "refused", "web_write")


BOTOCORE_POOL = """
import urllib3.connectionpool

class AWSPool(urllib3.connectionpool.HTTPConnectionPool):
    pass

def send(port):
    AWSPool("127.0.0.1", port, retries=False).urlopen("POST", "/", body=b"{}")
"""


def test_a_pool_of_botocore_stays_ungated_and_is_reported_under_its_name(
    control: ControlServer, port: int, tmp_path: Path
) -> None:
    package = tmp_path / "botocore"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "awsrequest.py").write_text(BOTOCORE_POOL)
    code = f"""
        import sys
        sys.path.insert(0, {str(tmp_path)!r})
        from botocore.awsrequest import send
        send({port})
    """
    result = run_agent(control, code)
    assert result.returncode == 0, result.stderr
    [notice] = read_notices(control)
    assert (notice["library"], notice["host"], notice["method"]) == (
        "botocore",
        "127.0.0.1",
        "POST",
    )
    assert read_calls(control) == []
