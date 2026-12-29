"""Requests that go around the pool, or name another host than the one they are sent to."""

import types
from collections.abc import Iterator
from typing import Any

import pytest
import urllib3
import urllib3.connection
import urllib3.util

from fakes.web_server import Web, closed_port
from scrimmage import http_gate, state, urllib3_gate
from scrimmage.config import Fault, Mock
from scrimmage.errors import ScrimmageRefused
from test_urllib3_gate import APPEND, LOCAL, gate, mock_of, restore


@pytest.fixture
def web() -> Iterator[Web]:
    server = Web()
    yield server
    server.stop()


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    yield
    restore()
    state.install(None)


def connect(web: Web) -> urllib3.connection.HTTPConnection:
    """Open a connection as a program does when it uses no pool."""
    return urllib3.connection.HTTPConnection("127.0.0.1", web.port, timeout=5)


# A connection with no pool.


@pytest.mark.parametrize(
    "connection_type", [urllib3.connection.HTTPConnection, urllib3.connection.HTTPSConnection]
)
def test_a_write_with_no_pool_is_refused_and_the_server_sees_nothing(
    web: Web, connection_type: type[urllib3.connection.HTTPConnection]
) -> None:
    sink = gate()
    with pytest.raises(ScrimmageRefused):
        connection_type("127.0.0.1", web.port, timeout=5).request("POST", "/w", body=b"x")
    assert web.hits == []
    assert [(line["call"], line["reason"]) for line in sink.calls()] == [(LOCAL, "web_write")]


def test_a_read_and_a_listed_write_with_no_pool_each_run_once(web: Web) -> None:
    sink = gate(real=(f"{LOCAL} POST /w",))
    connection = connect(web)
    for method, path, body in [("GET", "/r", b""), ("POST", "/w", b"x")]:
        connection.request(method, path, body=body)
        reply = connection.getresponse()
        assert (reply.status, reply.data) == (200, b'{"ok": true}')
    connection.close()
    assert [(hit.method, hit.path, hit.body) for hit in web.hits] == [
        ("GET", "/r", b""),
        ("POST", "/w", b"x"),
    ]
    assert [line["action"] for line in sink.calls()] == ["real", "real"]


def test_a_connection_fault_with_no_pool_raises_the_connection_error(web: Web) -> None:
    gate(faults=(Fault(LOCAL, "refused", "always"),))
    with pytest.raises(urllib3.exceptions.NewConnectionError):
        connect(web).request("GET", "/r")
    assert web.hits == []


@pytest.mark.parametrize(
    ("mocks", "faults"),
    [
        ((mock_of(json={"ok": 1}),), ()),
        ((), (Fault(LOCAL, "status 503", "always"),)),
        ((), (APPEND,)),
    ],
    ids=["mock", "fault that is a reply", "fault that changes the real reply"],
)
def test_a_mock_or_fault_that_needs_a_pool_is_refused_as_a_mistake_in_the_test(
    web: Web, mocks: tuple[Mock, ...], faults: tuple[Fault, ...]
) -> None:
    sink = gate(mocks=mocks, faults=faults)
    with pytest.raises(ScrimmageRefused):
        connect(web).request("GET", "/r")
    assert web.hits == []
    (line,) = sink.calls()
    assert (line["action"], line["reason"]) == ("refused", "unsupported_request")
    assert line["by_config"] is True
    assert line["mistake"].startswith("GET /r is sent on a connection with no pool")
    # The record must not claim a fault that the agent never met.
    assert "fault" not in line
    assert "fired" not in line


# A URL that names another host than the connection goes to.


def test_a_url_naming_another_host_with_no_pool_is_refused(web: Web) -> None:
    sink = gate(real=("http:allowed.example POST /w", f"{LOCAL} POST /w"))
    with pytest.raises(ScrimmageRefused) as refusal:
        connect(web).request("POST", "http://allowed.example/w", body=b"x")
    assert "names allowed.example while the socket goes to 127.0.0.1" in str(refusal.value)
    assert web.hits == []
    assert [line["call"] for line in sink.calls()] == [LOCAL]


@pytest.mark.parametrize("names_a_proxy", [False, True])
def test_a_url_naming_another_host_than_the_pool_goes_to_is_refused(
    web: Web, names_a_proxy: bool
) -> None:
    sink = gate(real=("http:allowed.example POST /w", f"{LOCAL} POST /w"))
    pool = urllib3.HTTPConnectionPool("127.0.0.1", web.port, retries=False)
    if names_a_proxy:  # anyone can set this, and the pool still goes to 127.0.0.1
        pool.proxy = urllib3.util.parse_url(f"http://allowed.example:{web.port}")
    with pytest.raises(ScrimmageRefused):
        pool.urlopen("POST", "http://allowed.example/w", body=b"x", assert_same_host=False)
    assert web.hits == []
    assert [(line["call"], line["reason"]) for line in sink.calls()] == [
        (LOCAL, "unsupported_request")
    ]


def test_a_dot_at_the_end_of_a_host_is_the_same_host(web: Web) -> None:
    gate(real=("http:localhost POST /w",))
    connection = urllib3.connection.HTTPConnection("localhost", web.port, timeout=5)
    connection.request("POST", "http://localhost./w", body=b"x")
    connection.getresponse()
    connection.close()
    assert [hit.method for hit in web.hits] == ["POST"]


# Proxies.


def test_a_write_through_a_forwarding_proxy_is_decided_on_the_target(web: Web) -> None:
    sink = gate(real=("http:shop.example POST /w",))
    proxy = urllib3.ProxyManager(web.url())
    assert proxy.request("POST", "http://shop.example/w", body=b"x", timeout=5).status == 200
    assert [(hit.method, hit.path) for hit in web.hits] == [("POST", "http://shop.example/w")]
    assert [(line["call"], line["action"]) for line in sink.calls()] == [
        ("http:shop.example", "real")
    ]


def test_an_ipv6_forwarding_proxy_is_still_a_proxy() -> None:
    sink = gate(real=("http:shop.example POST /w",))
    proxy = urllib3.ProxyManager(f"http://[::1]:{closed_port()}", retries=False)
    with pytest.raises(urllib3.exceptions.ProxyError):  # allowed, and then nothing listens there
        proxy.request("POST", "http://shop.example/w", body=b"x", timeout=5)
    assert [(line["call"], line["action"]) for line in sink.calls()] == [
        ("http:shop.example", "real")
    ]


def test_a_connect_tunnel_is_decided_on_the_targets_port_not_the_proxys() -> None:
    connection = urllib3.connection.HTTPConnection("127.0.0.1", 3128)
    connection.set_tunnel("shop.example", 8443)
    pool = urllib3.HTTPConnectionPool("127.0.0.1", 3128)
    view = urllib3_gate.view_of(pool, connection, "GET", "/x", {})
    assert (view.host, view.port) == ("shop.example", 8443)


# Installing the gate.


class PoolWithoutMakeRequest:
    pass


class PoolOfUrllib3Version1:
    def _make_request(
        self, conn: Any, method: Any, url: Any, timeout: Any, chunked: Any, **kwargs: Any
    ) -> None: ...


@pytest.mark.parametrize("pool", [PoolWithoutMakeRequest, PoolOfUrllib3Version1])
def test_a_urllib3_the_gate_cannot_patch_stops_the_program(pool: type) -> None:
    before = dict(vars(pool))
    module = types.ModuleType("urllib3.connectionpool")
    vars(module)["HTTPConnectionPool"] = pool
    sink = gate()
    stops: list[str] = []
    context = http_gate.Context(state.current(), None, sink, stops.append)  # type: ignore[arg-type]
    urllib3_gate.patch(module, context)
    assert len(stops) == 1
    assert "does not have the functions" in stops[0]
    assert [line["notice"] for line in sink.lines] == ["structure"]
    assert dict(vars(pool)) == before
