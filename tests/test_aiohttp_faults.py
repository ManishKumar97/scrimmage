"""An injected connection fault gives an aiohttp program the same error as a real failure."""

import asyncio
import socket
from urllib.parse import urlsplit

import aiohttp
import pytest

from fakes.web_server import Web, closed_port
from scrimmage.config import Fault
from test_aiohttp_gate import SHOP, clean, counting, fetch, gate, send, web

__all__ = ["clean", "web"]  # the fixtures, used by name

LOCAL = "http:127.0.0.1"


def describe(error: BaseException | None) -> object:
    """The type and text of an error, and of every error Python links to it."""
    if error is None:
        return None
    text = str(error)
    lookup = error.__cause__ or error
    if isinstance(lookup, socket.gaierror):  # machines word a failed name lookup differently
        text = text.replace(str(lookup), "").replace(str(lookup.strerror), "")
    return (
        type(error),
        text,
        describe(error.__cause__),
        describe(error.__context__),
        error.__suppress_context__,
    )


@pytest.mark.parametrize("fault", ["refused", "dns", "reset"])
def test_an_injected_connection_fault_raises_what_the_real_failure_raises(
    web: Web, fault: str
) -> None:
    really_fails = {
        "refused": f"http://127.0.0.1:{closed_port()}/",
        "dns": "http://nothing.invalid/",
        "reset": web.url("/reset"),
    }
    url = really_fails[fault]  # used twice, because the error names the host and port
    with pytest.raises(OSError) as real:
        send("GET", url)

    sink = gate(faults=(Fault(f"http:{urlsplit(url).hostname}", fault, "always"),))
    with pytest.raises(OSError) as injected:
        send("GET", url)
    assert describe(injected.value) == describe(real.value)
    assert {line["action"] for line in sink.calls()} == {"fault"}


@pytest.mark.parametrize("fault", ["refused", "dns"])
def test_a_connection_fault_through_a_proxy_is_the_proxys_failure(fault: str) -> None:
    broken_proxies = {
        "refused": f"http://127.0.0.1:{closed_port()}",
        "dns": "http://proxy.invalid:3128",
    }
    proxy = broken_proxies[fault]
    with pytest.raises(OSError) as real:
        send("GET", f"http://{SHOP}/", proxy=proxy)

    sink = gate(faults=(Fault(f"http:{SHOP}", fault, "always"),))
    with pytest.raises(OSError) as injected:
        send("GET", f"http://{SHOP}/", proxy=proxy)
    assert describe(injected.value) == describe(real.value)
    assert [line["action"] for line in sink.calls()] == ["fault"]


@pytest.mark.parametrize(
    "timeout",
    [
        aiohttp.ClientTimeout(total=0.4),
        aiohttp.ClientTimeout(total=0.4, sock_read=20),
        aiohttp.ClientTimeout(total=20, sock_read=0.4),
        aiohttp.ClientTimeout(total=0, sock_read=0.4),  # aiohttp reads 0 as no timeout
        aiohttp.ClientTimeout(total=0.4, sock_read=0),
    ],
    ids=["total", "total first", "sock_read first", "total is 0", "sock_read is 0"],
)
def test_an_injected_timeout_raises_what_a_server_that_stalls_raises(
    web: Web, timeout: aiohttp.ClientTimeout
) -> None:
    """aiohttp raises a different error for each of the two timeouts."""
    with pytest.raises(TimeoutError) as real:
        send("GET", web.url("/stall"), timeout=timeout)

    gate(faults=(Fault(LOCAL, "timeout", "always"),))
    with pytest.raises(TimeoutError) as injected:
        send("GET", web.url("/works"), timeout=timeout)
    assert describe(injected.value) == describe(real.value)


def test_a_timeout_fault_uses_the_timeout_of_the_session(web: Web) -> None:
    gate(faults=(Fault(LOCAL, "timeout", "always"),))

    async def get() -> None:
        timeout = aiohttp.ClientTimeout(sock_read=3)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            await session.get(web.url("/x"))

    with pytest.raises(aiohttp.SocketTimeoutError):
        asyncio.run(get())


def test_a_timeout_fault_works_when_the_caller_turned_timeouts_off(web: Web) -> None:
    gate(faults=(Fault(LOCAL, "timeout", "always"),))
    with pytest.raises(TimeoutError):
        send("GET", web.url("/x"), timeout=None)


@pytest.mark.parametrize("fault", ["refused", "dns", "timeout"])
def test_a_session_can_send_again_after_a_fault(web: Web, fault: str) -> None:
    sink = gate(faults=(Fault(LOCAL, fault, "first 1"),))

    async def get_twice() -> int:
        async with aiohttp.ClientSession() as session:
            with pytest.raises(OSError):
                await fetch(session, "GET", web.url("/x"))
            status, _, _ = await fetch(session, "GET", web.url("/x"))
            return status

    assert asyncio.run(get_twice()) == 200
    assert [line["action"] for line in sink.calls()] == ["fault", "real"]
    assert len(web.hits) == 1  # the faulted request was never sent


def test_aiohttp_retries_a_read_after_a_reset_fault(web: Web) -> None:
    sink = gate(faults=(Fault(LOCAL, "reset", "first 1"),))
    assert send("GET", web.url("/x"))[0] == 200
    assert [line["action"] for line in sink.calls()] == ["fault", "real"]
    assert len(web.hits) == 1  # the faulted request was never sent


def test_aiohttp_does_not_retry_a_write_after_a_reset_fault(web: Web) -> None:
    accepted = counting(web)
    sink = gate(real=(f"{LOCAL} POST /w",), faults=(Fault(LOCAL, "reset", "first 1"),))
    with pytest.raises(aiohttp.ClientOSError):
        send("POST", web.url("/w"), b"x")
    assert [line["action"] for line in sink.calls()] == ["fault"]
    assert accepted == []  # the fault opened no connection
