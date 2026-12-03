"""An injected connection fault is the failure a real one leaves, down to its exception chain.

Each case sends the same request twice: once to a server that really fails that way (a closed
port, a name that does not resolve, a server that resets, a server that stalls), and once with
the fault injected on a request that would have succeeded. What the caller catches must match:
the exception type, its message, and what its __cause__ and __context__ link to at each step.
"""

import asyncio
import re
from collections.abc import Iterator
from typing import Any

import aiohttp
import pytest

from fakes.web_server import Web, closed_port
from scrimmage import state
from scrimmage.config import Fault
from test_aiohttp_gate import ORIGINAL, SESSION, counting, gate, send

WORDS = ["refused", "dns", "reset", "timeout"]
# The timeouts a program can set, and the error each one gives when a server stalls.
TIMEOUTS = {
    "the total timeout": aiohttp.ClientTimeout(total=0.4),
    "a number, which is the total": 0.4,
    "sock_read": aiohttp.ClientTimeout(sock_read=0.4),
    "both set, sock_read first": aiohttp.ClientTimeout(total=20, sock_read=0.4),
}


@pytest.fixture
def web() -> Iterator[Web]:
    server = Web()
    yield server
    server.stop()


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    yield
    SESSION._request = ORIGINAL  # type: ignore[method-assign]
    state.install(None)


def shape(error: BaseException | None, word: str = "") -> object:
    """The exception as a raise leaves it: type, message, and the links it came from."""
    if error is None:
        return None
    text = re.sub(r"0x[0-9a-f]+", "0x", str(error))
    text = re.sub(r"\[Errno -?\d+\][^)',]*", "[Errno]", text)  # a resolver's own wording differs
    if word == "dns":
        text = re.sub(r"(ssl:\S+) \[[^\]]*\]", r"\1 [the resolver's words]", text)
    return (
        type(error).__module__ + "." + type(error).__name__,
        text,
        shape(error.__cause__, word),
        shape(error.__context__, word),
        error.__suppress_context__,
    )


def outcome(url: str, **kw: Any) -> BaseException:
    try:
        send("GET", url, **kw)
    except BaseException as exc:
        return exc
    raise AssertionError("the request did not fail")


def real_target(word: str, web: Web) -> str:
    return {
        "refused": f"http://127.0.0.1:{closed_port()}/x",
        "dns": "http://nothing.invalid/x",
        "reset": web.url("/reset"),
        "timeout": web.url("/stall"),
    }[word]


@pytest.mark.parametrize("word", ["refused", "dns", "reset"])
def test_an_injected_connection_fault_raises_what_the_real_failure_raises(
    web: Web, word: str
) -> None:
    target = real_target(word, web)
    real = outcome(target)
    reached = len(web.hits)
    host = target.split("/")[2].partition(":")[0]
    # The same request again, with the fault in front of it: nothing is sent.
    sink = gate(faults=(Fault(f"http:{host}", word, "always"),))
    injected = outcome(target)
    assert shape(injected, word) == shape(real, word)
    assert {x["action"] for x in sink.calls()} == {"fault"}
    assert len(web.hits) == reached


@pytest.mark.parametrize("name", TIMEOUTS)
def test_an_injected_timeout_raises_what_a_server_that_stalls_raises(web: Web, name: str) -> None:
    real = outcome(web.url("/stall"), timeout=TIMEOUTS[name])
    reached = len(web.hits)
    sink = gate(faults=(Fault("http:127.0.0.1", "timeout", "always"),))
    injected = outcome(web.url("/stall"), timeout=TIMEOUTS[name])
    assert shape(injected) == shape(real)
    assert {x["action"] for x in sink.calls()} == {"fault"}
    assert len(web.hits) == reached


def test_the_two_timeouts_are_told_apart_by_what_the_call_set(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "timeout", "always"),))
    total = outcome(web.url("/x"), timeout=aiohttp.ClientTimeout(total=5))
    sock = outcome(web.url("/x"), timeout=aiohttp.ClientTimeout(sock_read=5))
    assert type(total) is TimeoutError and isinstance(total.__cause__, asyncio.CancelledError)
    assert type(sock) is aiohttp.SocketTimeoutError and sock.__cause__ is None


def test_a_timeout_fault_is_a_timeout_even_when_the_caller_set_none(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "timeout", "always"),))
    assert type(outcome(web.url("/x"), timeout=None)) is TimeoutError
    assert type(outcome(web.url("/x"))) is TimeoutError  # the session's own default


def test_a_sessions_timeout_decides_the_error_as_the_calls_does(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "timeout", "always"),))

    async def go() -> BaseException:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(sock_read=3)) as s:
            try:
                await s.get(web.url("/x"))
            except BaseException as exc:
                return exc
        raise AssertionError("the request did not fail")

    assert type(asyncio.run(go())) is aiohttp.SocketTimeoutError


def test_a_connection_fault_through_a_proxy_is_the_proxys_failure(web: Web) -> None:
    """The socket that fails is the proxy's, so aiohttp names the proxy."""
    dead = f"http://127.0.0.1:{closed_port()}"
    real = outcome("http://shop.example.test/x", proxy=dead)
    gate(faults=(Fault("http:shop.example.test", "refused", "always"),))
    injected = outcome("http://shop.example.test/x", proxy=dead)
    assert type(real) is aiohttp.ClientProxyConnectionError
    assert shape(injected) == shape(real)


def test_a_dns_fault_through_a_proxy_is_the_proxys_failure(web: Web) -> None:
    gone = "http://proxy.invalid:3128"
    real = outcome("http://shop.example.test/x", proxy=gone)
    gate(faults=(Fault("http:shop.example.test", "dns", "always"),))
    injected = outcome("http://shop.example.test/x", proxy=gone)
    assert shape(injected, "dns") == shape(real, "dns")


def test_a_refused_fault_over_https_names_the_ssl_setting_as_a_real_one_does(web: Web) -> None:
    url = f"https://127.0.0.1:{closed_port()}/x"
    real = outcome(url)
    gate(faults=(Fault("http:127.0.0.1", "refused", "always"),))
    assert shape(outcome(url)) == shape(real)


def test_an_injected_connection_fault_opens_no_connection(web: Web) -> None:
    accepted = counting(web)
    gate(faults=(Fault("http:127.0.0.1", "reset", "always"),))
    assert type(outcome(web.url("/x"))) is aiohttp.ClientOSError
    assert accepted == [] and web.hits == []


@pytest.mark.parametrize("word", ["refused", "dns", "timeout"])
def test_a_fault_on_the_first_attempt_is_not_retried_by_aiohttp(web: Web, word: str) -> None:
    """aiohttp does not retry a failed connect or a timeout, so the second request is the
    caller's own and runs for real."""
    sink = gate(faults=(Fault("http:127.0.0.1", word, "first 1"),))
    with pytest.raises((aiohttp.ClientError, TimeoutError)):
        send("GET", web.url("/x"), timeout=aiohttp.ClientTimeout(total=5))
    assert send("GET", web.url("/x"))[0] == 200
    assert [x["action"] for x in sink.calls()] == ["fault", "real"]


def test_a_reset_on_the_first_attempt_of_a_get_is_retried_and_the_second_attempt_runs(
    web: Web,
) -> None:
    """aiohttp retries an idempotent request whose connection dropped, once. The retry goes
    through the gate again, as the second attempt, and runs."""
    sink = gate(faults=(Fault("http:127.0.0.1", "reset", "first 1"),))
    assert send("GET", web.url("/x"))[0] == 200
    assert [x["action"] for x in sink.calls()] == ["fault", "real"]
    assert [h.path for h in web.hits] == ["/x"]


def test_a_reset_that_always_fires_on_a_write_is_not_retried(web: Web) -> None:
    sink = gate(
        real=("http:127.0.0.1 POST /w",),
        faults=(Fault("http:127.0.0.1", "reset", "always"),),
    )
    with pytest.raises(aiohttp.ClientOSError):
        send("POST", web.url("/w"), b"x")
    assert [x["action"] for x in sink.calls()] == ["fault"]
    assert web.hits == []


def test_a_fault_leaves_the_session_able_to_send_the_next_request(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "refused", "first 1"),))

    async def go() -> int:
        async with aiohttp.ClientSession() as s:
            with pytest.raises(aiohttp.ClientConnectorError):
                await s.get(web.url("/x"))
            async with s.get(web.url("/x")) as reply:
                return reply.status

    assert asyncio.run(go()) == 200


def test_the_error_of_a_connection_fault_names_the_connection_key_of_the_request(
    web: Web,
) -> None:
    gate(faults=(Fault("http:127.0.0.1", "refused", "always"),))
    error: Any = outcome(web.url("/x"))
    assert (error.host, error.port, error.ssl) == ("127.0.0.1", web.port, True)
