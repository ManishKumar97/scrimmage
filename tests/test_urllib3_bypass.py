"""Ways a request can go around the pool, and what a connection with no pool is held to.

Each test is judged by what the server received: a refused request leaves its list empty.
"""

import socket
import threading
import types
from collections.abc import Iterator
from typing import Any

import pytest
import requests
import urllib3
import urllib3.connection
import urllib3.connectionpool
import urllib3.util
from requests.adapters import HTTPAdapter

from fakes.web_server import Web
from scrimmage import http_gate, state, urllib3_gate
from scrimmage.config import Fault
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from test_urllib3_gate import CONN, CONN_ORIGINAL, ORIGINAL, POOL, Sink, gate, mock_of


@pytest.fixture
def web() -> Iterator[Web]:
    server = Web()
    yield server
    server.stop()


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    yield
    POOL._make_request = ORIGINAL  # type: ignore[method-assign]
    CONN.request = CONN_ORIGINAL  # type: ignore[method-assign]
    state.install(None)


def bare(web: Web) -> urllib3.connection.HTTPConnection:
    return urllib3.connection.HTTPConnection("127.0.0.1", web.port, timeout=5)


def test_a_write_on_a_connection_with_no_pool_is_refused_and_the_server_sees_nothing(
    web: Web,
) -> None:
    sink = gate()
    connection = bare(web)
    with pytest.raises(ScrimmageRefused):
        connection.request("POST", "/w", body=b"x")
    assert web.hits == []
    assert [(x["call"], x["reason"]) for x in sink.calls()] == [("http:127.0.0.1", "web_write")]


def test_a_listed_write_on_a_connection_with_no_pool_goes_once_and_is_one_line(web: Web) -> None:
    sink = gate(real=("http:127.0.0.1 POST /w",))
    connection = bare(web)
    connection.request("POST", "/w", body=b"x")
    assert connection.getresponse().status == 200
    connection.close()
    assert [(h.method, h.path) for h in web.hits] == [("POST", "/w")]
    assert [x["action"] for x in sink.calls()] == ["real"]


def test_a_read_on_a_connection_with_no_pool_runs_and_is_one_line(web: Web) -> None:
    sink = gate()
    connection = bare(web)
    connection.request("GET", "/r")
    assert connection.getresponse().status == 200
    connection.close()
    assert [h.method for h in web.hits] == ["GET"]
    assert [x["action"] for x in sink.calls()] == ["real"]


def test_a_request_a_pool_sends_is_decided_once_and_not_again_at_the_connection(web: Web) -> None:
    sink = gate()
    requests.get(web.url("/r"), timeout=5)
    assert len(sink.calls()) == 1


def test_the_tls_connection_is_gated_by_the_same_method() -> None:
    gate()
    assert urllib3.connection.HTTPSConnection.request is CONN.request


def test_a_connection_fault_on_a_connection_with_no_pool_raises_the_connection_error(
    web: Web,
) -> None:
    gate(faults=(Fault("http:127.0.0.1", "refused", "always"),))
    with pytest.raises(urllib3.exceptions.NewConnectionError):
        bare(web).request("GET", "/r")
    assert web.hits == []


def test_a_mock_cannot_be_given_to_a_connection_with_no_pool_so_it_is_refused(web: Web) -> None:
    sink = gate(mocks=(mock_of(json={"ok": 1}),))
    with pytest.raises(ScrimmageRefused):
        bare(web).request("GET", "/r")
    assert web.hits == []
    assert [x["reason"] for x in sink.calls()] == ["unsupported_request"]


def test_a_url_naming_another_host_is_decided_on_the_host_the_socket_reaches(web: Web) -> None:
    """The write is listed for allowed.example. The pool is for 127.0.0.1 and has no proxy, so
    the request would go to 127.0.0.1, which is not listed."""
    sink = gate(real=("http:allowed.example POST /w",))
    pool = urllib3.HTTPConnectionPool("127.0.0.1", web.port, retries=False)
    with pytest.raises(ScrimmageRefused):
        pool.urlopen("POST", "http://allowed.example/w", body=b"x", assert_same_host=False)
    assert web.hits == []
    assert [x["call"] for x in sink.calls()] == ["http:127.0.0.1"]


def test_a_url_naming_another_host_is_refused_even_when_the_real_host_is_listed(
    web: Web,
) -> None:
    sink = gate(real=("http:127.0.0.1 POST /w",))
    pool = urllib3.HTTPConnectionPool("127.0.0.1", web.port, retries=False)
    with pytest.raises(ScrimmageRefused):
        pool.urlopen("POST", "http://allowed.example/w", body=b"x", assert_same_host=False)
    assert web.hits == []
    assert [x["reason"] for x in sink.calls()] == ["unsupported_request"]


def module_with(pool: type) -> types.ModuleType:
    module = types.ModuleType("urllib3.connectionpool")
    module.__dict__["HTTPConnectionPool"] = pool
    return module


class Stops:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def __call__(self, message: str) -> None:
        self.messages.append(message)


def structure_run() -> tuple[http_gate.Context, Stops, Sink]:
    sink = Sink()
    run = state.RunState(Plan("r", "t", "row", (), (), (), (), 60.0), sink, [])
    stops = Stops()
    return http_gate.Context(run, None, sink, stops), stops, sink  # type: ignore[arg-type]


def test_a_pool_with_no_make_request_stops_the_program_and_installs_no_gate() -> None:
    class Pool:
        def urlopen(self) -> None: ...

    ctx, stops, sink = structure_run()
    urllib3_gate.patch(module_with(Pool), ctx)
    assert len(stops.messages) == 1 and "does not have the functions" in stops.messages[0]
    assert [x["notice"] for x in sink.lines if "notice" in x] == ["structure"]
    assert not hasattr(Pool, "_make_request")


def test_a_make_request_shaped_as_in_1_26_stops_the_program_and_is_left_as_it_was() -> None:
    class Pool:
        def _make_request(
            self, conn: Any, method: Any, url: Any, timeout: Any, chunked: Any, **kw: Any
        ) -> None: ...

    before = Pool._make_request
    ctx, stops, _ = structure_run()
    urllib3_gate.patch(module_with(Pool), ctx)
    assert len(stops.messages) == 1
    assert Pool._make_request is before


def test_a_session_whose_pool_holds_one_blocking_connection_does_not_hang_on_mocks(
    web: Web,
) -> None:
    gate(mocks=(mock_of(json={"ok": 1}),))
    session = requests.Session()
    session.mount("http://", HTTPAdapter(pool_connections=1, pool_maxsize=1, pool_block=True))
    done: list[int] = []

    def two() -> None:
        for _ in range(2):
            done.append(session.get(web.url("/r"), timeout=5).status_code)

    worker = threading.Thread(target=two, daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the second mocked request waits for a connection that is out"
    assert done == [200, 200]
    assert web.hits == []


def proxy_named(host: str) -> Any:
    return urllib3.util.parse_url(f"http://{host}:8080")


def test_a_pool_that_names_a_proxy_it_does_not_use_is_not_a_forwarding_proxy(web: Web) -> None:
    """pool.proxy is a public attribute. It is believed only when the socket goes there."""
    sink = gate(real=("http:allowed.example POST /w", "http:127.0.0.1 POST /w"))
    pool = urllib3.HTTPConnectionPool("127.0.0.1", web.port, retries=False)
    pool.proxy = proxy_named("allowed.example")
    with pytest.raises(ScrimmageRefused):
        pool.urlopen("POST", "http://allowed.example/w", body=b"x", assert_same_host=False)
    assert web.hits == []
    assert [(x["call"], x["reason"]) for x in sink.calls()] == [
        ("http:127.0.0.1", "unsupported_request")
    ]


def test_a_real_ipv6_forwarding_proxy_is_decided_on_the_target_host_and_goes_through() -> None:
    """The pool names the proxy as [::1] and its connection says ::1: the same host."""
    listener = socket.socket(socket.AF_INET6)
    listener.bind(("::1", 0))
    listener.listen(1)
    seen: list[str] = []

    def proxy() -> None:
        peer, _ = listener.accept()
        with peer:
            data = b""
            while b"\r\n\r\n" not in data:
                data += peer.recv(4096)
            seen.append(data.split(b"\r\n")[0].decode())
            peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    worker = threading.Thread(target=proxy, daemon=True)
    worker.start()
    sink = gate(real=("http:shop.example GET /x",))
    manager = urllib3.ProxyManager(f"http://[::1]:{listener.getsockname()[1]}", retries=False)
    reply = manager.request("GET", "http://shop.example/x", timeout=5)
    worker.join(5)
    listener.close()
    assert reply.status == 200
    assert seen == ["GET http://shop.example/x HTTP/1.1"]
    assert [(x["call"], x["action"]) for x in sink.calls()] == [("http:shop.example", "real")]


def test_a_pool_built_with_a_false_proxy_is_refused_the_same_way(web: Web) -> None:
    sink = gate(real=("http:allowed.example POST /w", "http:127.0.0.1 POST /w"))
    pool = urllib3.HTTPConnectionPool(
        "127.0.0.1", web.port, retries=False, _proxy=proxy_named("allowed.example")
    )
    with pytest.raises(ScrimmageRefused):
        pool.urlopen("POST", "http://allowed.example/w", body=b"x", assert_same_host=False)
    assert web.hits == []
    assert [x["call"] for x in sink.calls()] == ["http:127.0.0.1"]


def test_a_pool_whose_proxy_is_the_socket_it_goes_to_is_a_forwarding_proxy(web: Web) -> None:
    gate(real=("http:allowed.example POST /w",))
    pool = urllib3.HTTPConnectionPool("127.0.0.1", web.port, retries=False)
    pool.proxy = urllib3.util.parse_url(f"http://127.0.0.1:{web.port}")
    pool.urlopen("POST", "http://allowed.example/w", body=b"x", assert_same_host=False)
    assert [h.method for h in web.hits] == ["POST"]


@pytest.mark.parametrize("word", ["slow 1s", "garble", "append", "truncate"])
def test_a_carried_fault_on_a_connection_with_no_pool_is_refused_and_not_claimed(
    web: Web, word: str
) -> None:
    sink = gate(faults=(Fault("http:127.0.0.1", word, "always"),))
    with pytest.raises(ScrimmageRefused):
        bare(web).request("GET", "/r")
    assert web.hits == []
    (line,) = sink.calls()
    assert line["action"] == "refused" and line["reason"] == "unsupported_request"
    assert "fault" not in line and "fired" not in line


def test_a_refusal_for_a_request_that_cannot_be_decided_is_a_mistake_in_the_test(
    web: Web,
) -> None:
    sink = gate(mocks=(mock_of(json={"ok": 1}),))
    with pytest.raises(ScrimmageRefused):
        bare(web).request("GET", "/r")
    (line,) = sink.calls()
    assert line["by_config"] is True
    assert line["mistake"].startswith("GET /r is sent on a connection with no pool")


def test_a_url_naming_another_host_on_a_connection_with_no_pool_says_which(web: Web) -> None:
    sink = gate(real=("http:allowed.example POST /w", "http:127.0.0.1 POST /w"))
    with pytest.raises(ScrimmageRefused) as caught:
        bare(web).request("POST", "http://allowed.example/w", body=b"x")
    assert web.hits == []
    assert "names allowed.example while the socket goes to 127.0.0.1" in str(caught.value)
    assert [x["call"] for x in sink.calls()] == ["http:127.0.0.1"]


def test_a_dot_at_the_end_of_a_host_is_the_same_host(web: Web) -> None:
    gate(real=("http:localhost POST /w",))
    connection = urllib3.connection.HTTPConnection("localhost", web.port, timeout=5)
    connection.request("POST", "http://localhost./w", body=b"x")
    connection.getresponse().read()
    connection.close()
    assert [h.method for h in web.hits] == ["POST"]
    with pytest.raises(ScrimmageRefused):
        bare(web).request("POST", "http://localhost/w", body=b"x")
    assert len(web.hits) == 1


def test_a_connect_tunnel_is_decided_on_the_targets_port_not_the_proxys() -> None:
    connection = urllib3.connection.HTTPConnection("127.0.0.1", 3128)
    connection.set_tunnel("shop.example", 8443)
    pool = urllib3.HTTPConnectionPool("127.0.0.1", 3128)
    view = urllib3_gate.view_of(pool, connection, "GET", "/x", {})
    assert (view.host, view.port) == ("shop.example", 8443)
