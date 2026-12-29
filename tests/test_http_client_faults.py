"""An injected connection fault gives the caller the same error as a real failed connection."""

import http.client
import re
import ssl
import urllib.request
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from fakes.web_server import Web, closed_port
from scrimmage.config import Fault
from test_http_client_gate import LOCAL, authority, clean, gate, tls, trusting, web

__all__ = ["authority", "clean", "tls", "web"]  # the fixtures, used by name

TIMEOUT = 1


def get_with_urllib(url: str, context: ssl.SSLContext | None = None) -> None:
    urllib.request.urlopen(url, timeout=TIMEOUT, context=context).read()


def get_with_http_client(url: str) -> None:
    parts = urlsplit(url)
    with closing(http.client.HTTPConnection(parts.netloc, timeout=TIMEOUT)) as conn:
        conn.request("GET", parts.path)
        conn.getresponse().read()


def describe(error: BaseException | None) -> object:
    """The type and text of an error, and of every error Python links to it."""
    if error is None:
        return None
    # Machines word a failed name lookup differently. Only those errors have a negative number.
    text = re.sub(r"\[Errno -\d+\] [^>]*", "[name lookup failed]", str(error))
    return (
        type(error),
        text,
        describe(error.__cause__),
        describe(error.__context__),
        error.__suppress_context__,
    )


@pytest.mark.parametrize("get", [get_with_urllib, get_with_http_client])
@pytest.mark.parametrize("fault", ["refused", "dns", "reset", "timeout"])
def test_an_injected_fault_raises_what_the_real_failure_raises(
    web: Web, fault: str, get: Callable[[str], None]
) -> None:
    really_fails = {
        "refused": f"http://127.0.0.1:{closed_port()}/",
        "dns": "http://nothing.invalid/",
        "reset": web.url("/reset"),
        "timeout": web.url("/stall"),
    }
    with pytest.raises(OSError) as real:
        get(really_fails[fault])

    sink = gate(faults=(Fault(LOCAL, fault, "always"),))
    with pytest.raises(OSError) as injected:
        get(web.url("/works"))
    assert describe(injected.value) == describe(real.value)
    assert [line["action"] for line in sink.calls()] == ["fault"]
    assert "/works" not in [hit.path for hit in web.hits]


def test_a_timeout_fault_over_https_raises_what_a_real_timeout_raises(
    tls: Web, authority: Path
) -> None:
    """Python words a timeout over HTTPS differently."""
    context = trusting(authority)
    with pytest.raises(TimeoutError) as real:
        get_with_urllib(tls.url("/stall"), context)

    gate(faults=(Fault(LOCAL, "timeout", "always"),))
    with pytest.raises(TimeoutError) as injected:
        get_with_urllib(tls.url("/works"), context)
    assert describe(injected.value) == describe(real.value)
    assert [hit.path for hit in tls.hits] == ["/stall"]


def test_a_timeout_fault_works_when_the_caller_set_no_timeout(web: Web) -> None:
    gate(faults=(Fault(LOCAL, "timeout", "always"),))
    conn = http.client.HTTPConnection("127.0.0.1", web.port)
    conn.request("GET", "/x")
    with pytest.raises(TimeoutError, match="timed out"):
        conn.getresponse()
    assert conn.sock is None  # it never connected


def test_a_connection_can_send_again_after_a_reset_fault(web: Web) -> None:
    gate(faults=(Fault(LOCAL, "reset", "first 1"),))
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=5)
    conn.request("GET", "/x")
    with pytest.raises(ConnectionResetError):
        conn.getresponse()
    assert conn.sock is None  # it never connected
    conn.close()
    conn.request("GET", "/x")
    assert conn.getresponse().status == 200
    conn.close()
    assert len(web.hits) == 1


def test_a_refused_connection_must_be_closed_before_it_can_send_again(web: Web) -> None:
    real = http.client.HTTPConnection("127.0.0.1", closed_port(), timeout=5)
    with pytest.raises(ConnectionRefusedError):
        real.request("GET", "/x")
    with pytest.raises(http.client.CannotSendRequest):
        real.request("GET", "/x")

    gate(faults=(Fault(LOCAL, "refused", "first 1"),))
    injected = http.client.HTTPConnection("127.0.0.1", web.port, timeout=5)
    with pytest.raises(ConnectionRefusedError):
        injected.request("GET", "/x")
    with pytest.raises(http.client.CannotSendRequest):
        injected.request("GET", "/x")
    injected.close()
    injected.request("GET", "/x")
    assert injected.getresponse().status == 200
    injected.close()
    assert len(web.hits) == 1
