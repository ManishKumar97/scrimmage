"""An injected connection fault is the failure a real one leaves, down to its exception chain.

Each case sends the same request twice: once to a server that really fails that way (a closed
port, a name that does not resolve, a server that resets, a server that stalls), and once with
the fault injected on a request that would have succeeded. What the caller catches must match:
the exception type, its message, and what its __cause__ and __context__ link to at each step.
"""

import re
from collections.abc import Iterator
from typing import Any

import pytest
import requests
import urllib3
import urllib3.connectionpool

from fakes.web_server import Web, closed_port
from scrimmage import state
from scrimmage.config import Fault
from test_urllib3_gate import ORIGINAL, POOL, gate

WORDS = ["refused", "dns", "reset", "timeout"]
CLIENTS = ["requests", "urllib3 with no retries", "urllib3 with Retry(3)"]


@pytest.fixture
def web() -> Iterator[Web]:
    server = Web()
    yield server
    server.stop()


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    yield
    POOL._make_request = ORIGINAL  # type: ignore[method-assign]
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


def outcome(client: str, url: str) -> BaseException:
    try:
        if client == "requests":
            requests.get(url, timeout=0.5)
        elif client == "urllib3 with no retries":
            urllib3.PoolManager(retries=False).request("GET", url, timeout=0.5)
        else:
            urllib3.PoolManager().request("GET", url, timeout=0.5)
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


@pytest.mark.parametrize(
    ("word", "error"),
    [
        ("refused", requests.ConnectionError),
        ("dns", requests.ConnectionError),
        ("reset", requests.ConnectionError),
        ("timeout", requests.ReadTimeout),
    ],
)
def test_requests_maps_an_injected_fault_to_its_own_error_as_for_a_real_one(
    web: Web, word: str, error: type[Exception]
) -> None:
    gate(faults=(Fault("http:127.0.0.1", word, "always"),))
    with pytest.raises(error) as caught:
        requests.get(web.url("/x"), timeout=0.5)
    assert type(caught.value) is error  # not ConnectTimeout, not a subclass of another kind
    assert web.hits == []


@pytest.mark.parametrize("word", WORDS)
def test_a_fault_on_the_first_attempt_is_retried_and_the_second_attempt_runs(
    web: Web, word: str
) -> None:
    """urllib3's Retry sits above the gate, so an injected failure meets it as a real one does."""
    sink = gate(faults=(Fault("http:127.0.0.1", word, "first 1"),))
    reply = urllib3.PoolManager(retries=urllib3.Retry(3, backoff_factor=0)).request(
        "GET", web.url("/x"), timeout=2
    )
    assert reply.status == 200
    assert [h.path for h in web.hits] == ["/x"]
    assert [x["action"] for x in sink.calls()] == ["fault", "real"]


def test_a_fault_is_decided_for_each_attempt_a_retry_makes(web: Web) -> None:
    sink = gate(faults=(Fault("http:127.0.0.1", "refused", "always"),))
    with pytest.raises(urllib3.exceptions.MaxRetryError):
        urllib3.PoolManager(retries=urllib3.Retry(2, backoff_factor=0)).request(
            "GET", web.url("/x")
        )
    assert [x["action"] for x in sink.calls()] == ["fault"] * 3  # the call and two retries
    assert web.hits == []


def test_a_timeout_fault_is_a_read_timeout_even_when_the_caller_set_none(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "timeout", "always"),))
    with pytest.raises(urllib3.exceptions.ReadTimeoutError) as caught:
        urllib3.PoolManager(retries=False).request("GET", web.url("/x"))
    assert "read timeout=None" in str(caught.value)


def test_a_fault_leaves_the_pool_able_to_send_the_next_request(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "reset", "first 1"),))
    manager = urllib3.PoolManager(retries=False, maxsize=1, block=True)
    with pytest.raises(urllib3.exceptions.ProtocolError):
        manager.request("GET", web.url("/x"), timeout=2)
    assert manager.request("GET", web.url("/x"), timeout=2).status == 200


def test_a_connection_fault_names_the_connection_the_pool_lent(web: Web) -> None:
    gate(faults=(Fault("http:127.0.0.1", "refused", "always"),))
    pool = urllib3.HTTPConnectionPool("127.0.0.1", web.port, retries=False)
    with pytest.raises(urllib3.exceptions.NewConnectionError) as caught:
        pool.urlopen("GET", "/x")
    error: Any = caught.value
    assert error.conn.host == "127.0.0.1" and error.conn.port == web.port
