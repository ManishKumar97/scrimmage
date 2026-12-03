"""An injected connection fault is the failure a real one leaves, down to its exception chain.

Each case sends the same request twice: once to a server that really fails that way (a closed
port, a name that does not resolve, a server that resets, a server that stalls), and once with
the fault injected on a request that would have succeeded. What the caller catches must match:
the exception type, its message, and what its __cause__ and __context__ link to at each step.
urllib.request wraps a failure of the request in URLError and lets one of the reply through raw;
bare http.client raises both raw.
"""

import http.client
import re
import ssl
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from fakes.web_server import Web, closed_port
from scrimmage import state
from scrimmage.config import Fault
from test_http_client_gate import (
    ORIGINAL,
    authority,  # noqa: F401
    gate,
    restore,
    tls,  # noqa: F401
    trusting,
)

WORDS = ["refused", "dns", "reset", "timeout"]
CLIENTS = ["urllib.request", "http.client"]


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


def shape(error: BaseException | None) -> object:
    """The exception as a raise leaves it: type, message, and the links it came from."""
    if error is None:
        return None
    text = re.sub(r"0x[0-9a-f]+", "0x", str(error))
    text = re.sub(r"\[Errno -?\d+\][^)',]*", "[Errno]", text)  # a resolver's own wording differs
    return (
        type(error).__name__,
        text,
        shape(error.__cause__),
        shape(error.__context__),
        error.__suppress_context__,
    )


def outcome(client: str, url: str, context: ssl.SSLContext | None = None) -> BaseException:
    try:
        if client == "urllib.request":
            urllib.request.urlopen(url, timeout=0.5, context=context).read()
        else:
            host, _, rest = url.partition("://")[2].partition("/")
            name, _, port = host.partition(":")
            if url.startswith("https"):
                conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                    name, int(port), timeout=0.5, context=context
                )
            else:
                conn = http.client.HTTPConnection(name, int(port or 80), timeout=0.5)
            try:
                conn.request("GET", "/" + rest)
                conn.getresponse().read()
            finally:
                conn.close()
    except BaseException as exc:
        return exc
    raise AssertionError("the request did not fail")


def real_target(word: str, web: Web) -> str:
    return {
        "refused": f"http://127.0.0.1:{closed_port()}/x",
        "dns": "http://nothing.invalid:80/x",
        "reset": web.url("/reset"),
        "timeout": web.url("/stall"),
    }[word]


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("word", WORDS)
def test_an_injected_fault_raises_what_the_real_failure_raises(
    web: Web, word: str, client: str
) -> None:
    target = real_target(word, web)
    real = outcome(client, target)
    reached = len(web.hits)
    host = target.split("/")[2].partition(":")[0]
    # The same request again, with the fault in front of it: nothing is sent.
    sink = gate(faults=(Fault(f"http:{host}", word, "always"),))
    injected = outcome(client, target)
    assert shape(injected) == shape(real)
    assert {x["action"] for x in sink.calls()} == {"fault"}
    assert len(web.hits) == reached


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("word", ["refused", "dns", "timeout"])
def test_an_injected_fault_over_https_raises_what_the_real_failure_raises(
    tls: Web,  # noqa: F811
    authority: Path,  # noqa: F811
    word: str,
    client: str,
) -> None:
    context = trusting(authority)
    target = {
        "refused": f"https://127.0.0.1:{closed_port()}/x",
        "dns": "https://nothing.invalid:443/x",
        "timeout": tls.url("/stall", host="localhost"),
    }[word]
    real = outcome(client, target, context)
    host = target.split("/")[2].partition(":")[0]
    sink = gate(faults=(Fault(f"http:{host}", word, "always"),))
    injected = outcome(client, target, context)
    assert shape(injected) == shape(real)
    assert {x["action"] for x in sink.calls()} == {"fault"}


def test_urllib_wraps_a_failure_of_the_request_and_not_one_of_the_reply(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "refused", "first 1"),
                 Fault("http:127.0.0.1", "reset", "first 2"),
                 Fault("http:127.0.0.1", "timeout", "first 3")))  # fmt: skip
    assert type(outcome("urllib.request", web.url("/x"))) is urllib.error.URLError
    assert type(outcome("urllib.request", web.url("/x"))) is ConnectionResetError
    assert type(outcome("urllib.request", web.url("/x"))) is TimeoutError
    assert web.hits == []


def test_a_fault_leaves_the_connection_able_to_send_the_next_request(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "reset", "first 1"),))
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=2)
    conn.request("GET", "/x")
    with pytest.raises(ConnectionResetError):
        conn.getresponse()
    conn.close()
    conn.request("GET", "/x")
    assert conn.getresponse().status == 200
    conn.close()
    assert len(web.hits) == 1


def test_a_timeout_fault_is_a_read_timeout_even_when_the_caller_set_none(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "timeout", "always"),))
    conn = http.client.HTTPConnection("127.0.0.1", web.port)  # no timeout given
    conn.request("GET", "/x")
    with pytest.raises(TimeoutError, match="timed out"):
        conn.getresponse()
    assert web.hits == []


def test_the_originals_are_not_the_gated_methods_once_restored() -> None:
    gate()
    restore()
    assert http.client.HTTPConnection.request is ORIGINAL[0]


@pytest.mark.parametrize("word", ["refused", "dns"])
def test_a_failed_connect_leaves_the_connection_as_a_real_one_does(web: Web, word: str) -> None:
    """After a real failed connect the request counts as sent, so another is refused by
    http.client until the connection is closed. An injected failure leaves the same state."""
    target = real_target(word, web)
    host, _, port = target.split("/")[2].partition(":")

    def second_request(conn: http.client.HTTPConnection) -> type[BaseException]:
        with pytest.raises(OSError):
            conn.request("GET", "/x")
        with pytest.raises(http.client.HTTPException) as caught:
            conn.request("GET", "/x")
        conn.close()
        with pytest.raises(OSError):  # closed, it tries to connect again
            conn.request("GET", "/x")
        return type(caught.value)

    real = second_request(http.client.HTTPConnection(host, int(port), timeout=0.5))
    gate(faults=(Fault(f"http:{host}", word, "always"),))
    injected = second_request(http.client.HTTPConnection(host, int(port), timeout=0.5))
    assert injected is real is http.client.CannotSendRequest
