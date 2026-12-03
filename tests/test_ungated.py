"""A web request sent around the gate leaves a notice: library, host and method, nothing more."""

import http.client
import http.server
import json
import re
import select
import socket
import socketserver
import ssl
import threading
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from scrimmage import ungated
from scrimmage.client import ControlClient
from scrimmage.control import ControlServer
from scrimmage.records import RecordStore
from test_bootstrap import TOKEN, joined, plan, python

SECRET = "tok_5ecret_value"
pytestmark = pytest.mark.design("ungated.notice")


class Echo(http.server.BaseHTTPRequestHandler):
    """Answers with the method and the body it got, so a result can be compared byte for byte."""

    def reply(self) -> None:
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size) if size else b""
        data = json.dumps({"method": self.command, "body": body.decode()}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = reply

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


@pytest.fixture
def web() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def control(tmp_path: Path) -> Iterator[ControlServer]:
    server = ControlServer(TOKEN, RecordStore(tmp_path / "records"))
    server.start()
    yield server
    server.stop()


def notices(control: ControlServer) -> list[dict[str, Any]]:
    return [
        cast(dict[str, Any], line)
        for line in control.store.lines("run-1")
        if line.get("notice") == "ungated"
    ]


def run_agent(control: ControlServer, code: str, **env: str) -> list[dict[str, Any]]:
    """Run the agent code under a run. Its values come by the environment, because the
    program's command line is in the record."""
    control.open_run("run-1", "baseline", plan())
    done = python(code, joined(control, **env))
    assert done.returncode == 0, done.stderr
    return notices(control)


ENV = "import os; URL = os.environ['U']; PATHQ = os.environ['Q']\n"
# The clients Scrimmage does not gate. requests and urllib3 are gated, so a request through
# either is decided and never reported as one that went around.
CLIENTS = {
    "urllib.request": (
        "import urllib.request as u\n"
        "print(u.urlopen(u.Request(URL + PATHQ, data=b'x', method='DELETE')).read())",
        "DELETE",
    ),
    "aiohttp": (
        "import aiohttp, asyncio\n"
        "async def go():\n"
        "    async with aiohttp.ClientSession() as s:\n"
        "        async with s.post(URL + PATHQ, data='x') as r:\n"
        "            print(await r.text())\n"
        "asyncio.run(go())",
        "POST",
    ),
}


@pytest.mark.slow
@pytest.mark.parametrize("library", sorted(CLIENTS))
def test_a_request_through_an_ungated_client_writes_one_notice(
    control: ControlServer, web: str, library: str
) -> None:
    code, method = CLIENTS[library]
    [notice] = run_agent(control, ENV + code, U=web, Q=f"/pay?token={SECRET}")
    assert (notice["library"], notice["host"], notice["method"]) == (library, "127.0.0.1", method)
    assert "a write there is not stopped by Scrimmage" in notice["message"]


HAND_BUILT = {
    "urllib3": "import urllib3.connection as c\n",
    "http.client": "import http.client as c\n",
}


@pytest.mark.slow
@pytest.mark.parametrize("library", sorted(HAND_BUILT))
def test_a_request_built_by_hand_with_putrequest_is_warned_about_and_reaches_the_server(
    control: ControlServer, web: str, library: str
) -> None:
    """The limit is pinned: such a request is observed, not decided, so a write goes through
    and the only thing Scrimmage does is name the host and the method."""
    cls = "HTTPConnection"
    code = (
        ENV + HAND_BUILT[library] + f"conn = c.{cls}('127.0.0.1', int(URL.rsplit(':', 1)[1]))\n"
        "conn.putrequest('POST', '/pay')\n"
        "conn.putheader('Content-Length', '1')\n"
        "conn.endheaders(b'x')\n"
        "print(b''.join(iter(lambda: conn.sock.recv(4096), b'')).decode())\n"
        "conn.close()\n"
    )
    control.open_run("run-1", "baseline", plan())
    done = python(code, joined(control, U=web, Q=""))
    assert done.returncode == 0, done.stderr
    assert '"method": "POST"' in done.stdout  # the server received the write: one request
    [notice] = notices(control)
    assert (notice["host"], notice["method"]) == ("127.0.0.1", "POST")
    assert notice["library"] in (library, "http.client")
    assert "a write there is not stopped by Scrimmage" in notice["message"]


@pytest.mark.slow
@pytest.mark.parametrize("library", sorted(CLIENTS))
def test_no_part_of_the_path_or_query_reaches_the_record(
    control: ControlServer, web: str, library: str
) -> None:
    code, _ = CLIENTS[library]
    run_agent(control, ENV + code, U=web, Q=f"/pay?token={SECRET}")
    record = json.dumps(control.store.lines("run-1"))
    assert SECRET not in record and "/pay" not in record


@pytest.mark.slow
def test_a_get_says_it_was_not_gated(control: ControlServer, web: str) -> None:
    code = f"import urllib.request; urllib.request.urlopen({web!r} + '/a')"
    [notice] = run_agent(control, code)
    assert notice["method"] == "GET"
    assert "around the gate" in notice["message"] and "write" not in notice["message"]


@pytest.mark.slow
def test_a_repeated_request_is_one_notice_and_a_new_method_is_another(
    control: ControlServer, web: str
) -> None:
    code = (
        "import urllib.request as u\n"
        f"for _ in range(5): u.urlopen({web!r})\n"
        f"u.urlopen(u.Request({web!r}, data=b'x'))\n"
    )
    found = run_agent(control, code)
    assert [n["method"] for n in found] == ["GET", "POST"]


@pytest.mark.slow
def test_an_httpx_request_writes_no_notice_because_it_is_gated(
    control: ControlServer, web: str
) -> None:
    code = f"import httpx\ntry:\n    httpx.get({web!r})\nexcept Exception:\n    pass\n"
    assert run_agent(control, code) == []


@pytest.mark.slow
def test_importing_the_clients_without_a_request_writes_no_notice(control: ControlServer) -> None:
    code = "import requests, urllib3, urllib.request, aiohttp, http.client"
    assert run_agent(control, code) == []


@pytest.mark.slow
def test_the_observer_is_installed_inside_a_run_only(control: ControlServer) -> None:
    code = (
        "import http.client; "
        "print(hasattr(http.client.HTTPConnection.putrequest, '__scrimmage_ungated__'))"
    )
    outside = python(code, {"PYTHONPATH": joined(control)["PYTHONPATH"]})
    assert outside.stdout.strip() == "False"
    control.open_run("run-1", "baseline", plan())
    assert python(code, joined(control)).stdout.strip() == "True"


class Run:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str, str, dict[str, object] | None]] = []

    def notice(
        self, kind: str, library: str, message: str, extra: dict[str, object] | None = None
    ) -> None:
        self.lines.append((kind, library, message, extra))


class Process:
    def __init__(self, run: Run | None = None) -> None:
        self.run = run

    def current(self) -> Run | None:
        return self.run

    def notice(self, kind: str, library: str, message: str) -> None:
        raise AssertionError("a run is open")


@pytest.fixture
def watched(monkeypatch: pytest.MonkeyPatch) -> Run:
    run = Run()
    observer = ungated.Observer(cast(Any, Process(run)))
    monkeypatch.setattr(
        http.client.HTTPConnection, "putrequest", http.client.HTTPConnection.putrequest
    )
    ungated.patch_http_client(
        cast(Any, SimpleNamespace(HTTPConnection=http.client.HTTPConnection)), observer
    )
    return run


def test_the_control_channel_is_never_reported_and_the_agents_next_request_is(
    control: ControlServer, web: str, watched: Run
) -> None:
    client = ControlClient(control.url, TOKEN)
    client.request("POST", "/v1/ping")
    assert watched.lines == []
    urllib.request.urlopen(web).read()  # the agent, in the same thread, right after
    [(kind, library, _, extra)] = watched.lines
    assert (kind, library) == ("ungated", "urllib.request")
    assert extra is not None and extra["host"] == "127.0.0.1"


def test_a_failing_observer_lets_the_request_through(
    web: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken:
        def current(self) -> None:
            raise RuntimeError("the observer failed")

    monkeypatch.setattr(
        http.client.HTTPConnection, "putrequest", http.client.HTTPConnection.putrequest
    )
    observer = ungated.Observer(cast(Any, Broken()))
    module = cast(Any, SimpleNamespace(HTTPConnection=http.client.HTTPConnection))
    ungated.patch_http_client(module, observer)
    assert json.loads(urllib.request.urlopen(web).read())["method"] == "GET"


def test_the_result_is_byte_for_byte_the_same_with_and_without_the_observer(
    web: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def call() -> bytes:
        request = urllib.request.Request(web, data=b"payload", method="POST")
        return urllib.request.urlopen(request).read()

    without = call()
    run = Run()
    monkeypatch.setattr(
        http.client.HTTPConnection, "putrequest", http.client.HTTPConnection.putrequest
    )
    observer = ungated.Observer(cast(Any, Process(run)))
    ungated.patch_http_client(
        cast(Any, SimpleNamespace(HTTPConnection=http.client.HTTPConnection)), observer
    )
    assert call() == without and len(run.lines) == 1


def guarded(code: str) -> str:
    """The code, with a failed request let go: the request was still sent."""
    body = "".join(f"    {line}\n" for line in code.splitlines())
    return f"try:\n{body}except Exception:\n    pass\n"


KEY_LIKE = "sk-proj-ABCDEFGHIJKLMNOPQRSTUVWX0123456789abcd"


@pytest.mark.slow
@pytest.mark.parametrize("library", sorted(CLIENTS))
def test_a_login_in_the_url_never_reaches_the_record(
    control: ControlServer, web: str, library: str
) -> None:
    code, _ = CLIENTS[library]
    url = web.replace("http://", "http://usr9:pw5ecret@")
    # urllib.request cannot connect to a login in its host, and still names the request.
    [notice] = run_agent(control, ENV + guarded(code), U=url, Q="/p")
    assert notice["host"] == "127.0.0.1"
    record = json.dumps(control.store.lines("run-1"))
    assert "pw5ecret" not in record and "usr9" not in record


@pytest.mark.slow
@pytest.mark.parametrize("library", sorted(CLIENTS))
def test_a_host_that_looks_like_a_key_is_removed_from_the_record(
    control: ControlServer, library: str
) -> None:
    code, _ = CLIENTS[library]
    run_agent(control, ENV + guarded(code), U=f"http://{KEY_LIKE}.invalid", Q="/p")
    record = json.dumps(control.store.lines("run-1"))
    assert KEY_LIKE not in record
    assert [x for x in notices(control) if x["library"] == library]


class Proxy(socketserver.ThreadingTCPServer):
    """A forwarding proxy: an absolute-URL request, and CONNECT for a tunnel."""

    allow_reuse_address = True
    daemon_threads = True
    seen: list[tuple[str, str]]


class ProxyHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        server = cast(Proxy, self.server)
        method, target, _ = self.rfile.readline().decode().split()
        headers = b""
        while (line := self.rfile.readline()) not in (b"\r\n", b"\n", b""):
            headers += line
        server.seen.append((method, target))
        if method == "CONNECT":
            host, port = target.rsplit(":", 1)
            with socket.create_connection((host, int(port))) as upstream:
                self.wfile.write(b"HTTP/1.1 200 OK\r\n\r\n")
                self.wfile.flush()
                self.tunnel(upstream)
            return
        parts = urlsplit(target)
        with socket.create_connection((parts.hostname or "", parts.port or 80)) as upstream:
            self.forward(upstream, method, parts.path or "/", headers)

    def tunnel(self, upstream: socket.socket) -> None:
        while True:
            ready, _, _ = select.select([self.connection, upstream], [], [], 5)
            if not ready:
                return
            for sock in ready:
                data = sock.recv(65536)
                if not data:
                    return
                (upstream if sock is self.connection else self.connection).sendall(data)

    def forward(self, upstream: socket.socket, method: str, path: str, headers: bytes) -> None:
        upstream.sendall(f"{method} {path} HTTP/1.0\r\n".encode() + headers + b"\r\n")
        found = re.search(rb"(?i)content-length: *(\d+)", headers)
        if found:
            upstream.sendall(self.rfile.read(int(found.group(1))))
        while data := upstream.recv(65536):
            self.wfile.write(data)


@pytest.fixture
def proxy() -> Iterator[Proxy]:
    server = Proxy(("127.0.0.2", 0), ProxyHandler)
    server.seen = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def tls_web(tmp_path: Path) -> Iterator[str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .sign(key, hashes.SHA256())
    )
    pem, key_pem = tmp_path / "web.pem", tmp_path / "web.key"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem, key_pem)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://localhost:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def through(proxy: Proxy, *names: str) -> dict[str, str]:
    url = f"http://127.0.0.2:{proxy.server_address[1]}"
    return {**{name: url for name in names}, "NO_PROXY": "", "no_proxy": ""}


@pytest.mark.slow
def test_behind_a_forwarding_proxy_the_notice_names_the_target(
    control: ControlServer, web: str, proxy: Proxy
) -> None:
    target = web.replace("127.0.0.1", "localhost")
    code = f"import urllib.request as u; u.urlopen(u.Request({target!r} + '/x', data=b'y'))"
    env = through(proxy, "HTTP_PROXY", "http_proxy")
    [notice] = run_agent(control, code, **env)
    assert (notice["host"], notice["method"]) == ("localhost", "POST")
    assert proxy.seen and proxy.seen[0][0] == "POST"


@pytest.mark.slow
def test_through_a_connect_tunnel_the_notice_names_the_target_for_urllib(
    control: ControlServer, tls_web: str, proxy: Proxy
) -> None:
    code = (
        "import ssl, urllib.request as u\n"
        "c = ssl._create_unverified_context()\n"
        f"u.urlopen(u.Request({tls_web!r} + '/x', data=b'y'), context=c).read()"
    )
    [notice] = run_agent(control, code, **through(proxy, "HTTPS_PROXY", "https_proxy"))
    assert (notice["host"], notice["method"]) == ("localhost", "POST")


def calls(control: ControlServer) -> list[dict[str, Any]]:
    return [
        cast(dict[str, Any], line)
        for line in control.store.lines("run-1")
        if line.get("kind") == "http"
    ]


@pytest.mark.slow
def test_one_request_through_each_gated_client_is_one_decided_line_and_no_notice(
    control: ControlServer, web: str
) -> None:
    code = (
        "import os, httpx, httpx2, requests, urllib3\n"
        "u = os.environ['U']\n"
        "httpx.get(u + '/a')\n"
        "httpx2.get(u + '/b')\n"
        "requests.get(u + '/c')\n"
        "urllib3.PoolManager().request('GET', u + '/d')\n"
    )
    assert run_agent(control, code, U=web) == []
    assert [(x["path"], x["action"]) for x in calls(control)] == [
        ("/a", "real"),
        ("/b", "real"),
        ("/c", "real"),
        ("/d", "real"),
    ]


@pytest.mark.slow
def test_a_request_from_a_gated_client_that_http_client_also_sees_is_not_reported_twice(
    control: ControlServer, web: str
) -> None:
    """A listed write goes on to http.client, where the observer sits: the gate decided it, so
    the observer must say nothing."""
    control.open_run("run-1", "baseline", plan(real=["http:127.0.0.1 POST /w"]))
    code = f"import requests; requests.post({web!r} + '/w', data='x')"
    assert python(code, joined(control)).returncode == 0
    assert notices(control) == []
    assert [(x["method"], x["action"]) for x in calls(control)] == [("POST", "real")]


BOTOCORE_LIKE = (
    "import urllib3.connectionpool as pools\n"
    "\n"
    "class AWSPool(pools.HTTPConnectionPool):\n"
    "    pass\n"
    "\n"
    "def call(host, port):\n"
    "    return AWSPool(host, port, retries=False).urlopen('POST', '/', body=b'{}').data\n"
)


@pytest.mark.slow
def test_a_pool_of_botocore_stays_ungated_and_is_reported_under_its_name(
    control: ControlServer, web: str, tmp_path: Path
) -> None:
    package = tmp_path / "botocore"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "awsrequest.py").write_text(BOTOCORE_LIKE)
    port = web.rpartition(":")[2]
    code = (
        f"import sys; sys.path.insert(0, {str(tmp_path)!r})\n"
        f"from botocore.awsrequest import call; print(call('127.0.0.1', {port}))"
    )
    [notice] = run_agent(control, code)
    assert (notice["library"], notice["host"], notice["method"]) == (
        "botocore",
        "127.0.0.1",
        "POST",
    )
    assert calls(control) == []  # it was never decided, so it is no call line
