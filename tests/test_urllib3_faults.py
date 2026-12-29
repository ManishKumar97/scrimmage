"""An injected connection fault gives requests and urllib3 the same error as a real failure."""

import re
import ssl
from collections.abc import Callable
from pathlib import Path

import pytest
import requests
import urllib3

from fakes.web_server import Web, closed_port
from scrimmage.cert import make_certificates
from scrimmage.config import Fault
from test_urllib3_gate import LOCAL, clean, gate, web

__all__ = ["clean", "web"]  # the fixtures, used by name

FAULTS = ["refused", "dns", "reset", "timeout"]


def get_with_requests(url: str) -> None:
    requests.get(url, timeout=0.5)


def get_with_urllib3(url: str) -> None:
    urllib3.PoolManager(retries=False).request("GET", url, timeout=0.5)


def describe(error: BaseException | None) -> object:
    """The type and text of an error, and of every error Python links to it."""
    if error is None:
        return None
    # Machines word a failed name lookup differently. Only those errors have a negative number.
    text = re.sub(r"\[Errno -\d+\] [^)]*", "[name lookup failed]", str(error))
    return (
        type(error),
        text,
        describe(error.__cause__),
        describe(error.__context__),
        error.__suppress_context__,
    )


@pytest.mark.parametrize("get", [get_with_requests, get_with_urllib3])
@pytest.mark.parametrize("fault", FAULTS)
def test_an_injected_fault_raises_what_the_real_failure_raises(
    web: Web, fault: str, get: Callable[[str], None]
) -> None:
    # The error names the host and the port, so both requests go to the same URL.
    host, url = {
        "refused": (LOCAL, f"http://127.0.0.1:{closed_port()}/"),
        "dns": ("http:nothing.invalid", "http://nothing.invalid/"),
        "reset": (LOCAL, web.url("/reset")),
        "timeout": (LOCAL, web.url("/stall")),
    }[fault]
    with pytest.raises(Exception) as real:
        get(url)
    hits_before = len(web.hits)

    sink = gate(faults=(Fault(host, fault, "always"),))
    with pytest.raises(Exception) as injected:
        get(url)
    assert describe(injected.value) == describe(real.value)
    assert [line["action"] for line in sink.calls()] == ["fault"]
    assert len(web.hits) == hits_before


def test_an_injected_timeout_over_https_raises_what_a_server_that_stalls_raises(
    tmp_path: Path,
) -> None:
    files = make_certificates(tmp_path / "certificates", ips=("127.0.0.1",))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(files.cert, files.key)
    server = Web(tls=context)
    pool = urllib3.PoolManager(retries=False, ca_certs=str(files.ca))
    try:
        with pytest.raises(urllib3.exceptions.ReadTimeoutError) as real:
            pool.request("GET", server.url("/stall"), timeout=0.5)
        gate(faults=(Fault(LOCAL, "timeout", "always"),))
        with pytest.raises(urllib3.exceptions.ReadTimeoutError) as injected:
            pool.request("GET", server.url("/stall"), timeout=0.5)
    finally:
        server.stop()
    assert describe(injected.value) == describe(real.value)


@pytest.mark.parametrize("fault", FAULTS)
def test_a_retry_after_a_fault_reaches_the_server(web: Web, fault: str) -> None:
    sink = gate(faults=(Fault(LOCAL, fault, "first 1"),))
    # The retry fails if the fault kept the only connection of the pool.
    pool = urllib3.HTTPConnectionPool("127.0.0.1", web.port, maxsize=1, block=True)
    reply = pool.request("GET", "/works", timeout=2, pool_timeout=2)
    assert reply.status == 200
    assert [hit.path for hit in web.hits] == ["/works"]
    assert [line["action"] for line in sink.calls()] == ["fault", "real"]


def test_every_retry_meets_a_fault_that_is_always_on(web: Web) -> None:
    sink = gate(faults=(Fault(LOCAL, "refused", "always"),))
    with pytest.raises(urllib3.exceptions.MaxRetryError):
        urllib3.PoolManager(retries=2).request("GET", web.url("/works"))
    assert [line["action"] for line in sink.calls()] == ["fault"] * 3  # the call and two retries
    assert web.hits == []


def test_a_timeout_fault_works_when_the_caller_set_no_timeout(web: Web) -> None:
    gate(faults=(Fault(LOCAL, "timeout", "always"),))
    with pytest.raises(urllib3.exceptions.ReadTimeoutError, match="read timeout=None"):
        urllib3.PoolManager(retries=False).request("GET", web.url("/works"))
    assert web.hits == []
