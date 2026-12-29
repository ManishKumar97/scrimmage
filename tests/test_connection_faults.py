"""The refused, reset and dns faults on httpx and httpx2, sync and async."""

import asyncio
import errno
import os
import socket
import sys
import traceback
from typing import Any

import anyio
import httpcore
import httpcore2
import httpx
import httpx2
import openai
import pytest

from scrimmage import http_gate, state
from scrimmage.budget import Shortfall
from scrimmage.config import Fault
from test_http_gate import BODY, URL, Budget, Sink, gated, make_plan

__all__ = ["gated"]  # the fixture, used by name

LIBRARIES = {"httpx": httpx, "httpx2": httpx2}
# The library under each one, which opens the connections.
CORE = {"httpx": httpcore, "httpx2": httpcore2}
PATHS = [("httpx", True), ("httpx", False), ("httpx2", True), ("httpx2", False)]
PATH_IDS = ["httpx sync", "httpx async", "httpx2 sync", "httpx2 async"]
WEB = "https://inventory.acme.internal/stock/SKU-42"

REFUSED = ConnectionRefusedError(errno.ECONNREFUSED, os.strerror(errno.ECONNREFUSED))
RESET = ConnectionResetError(errno.ECONNRESET, os.strerror(errno.ECONNRESET))
UNKNOWN_HOST = socket.gaierror(socket.EAI_NONAME, "Name or service not known")
ALL_FAILED = OSError("All connection attempts failed")


class Counting(Budget):
    """A budget that counts how often it is asked for money."""

    def __init__(self) -> None:
        super().__init__(limit=1.0)
        self.asked = 0

    def reserve(self, *args: Any, **kwargs: Any) -> int | Shortfall:
        self.asked += 1
        return super().reserve(*args, **kwargs)


def never_stopped(why: str) -> None:
    """The gate calls this to stop the program, which no test here expects."""
    raise RuntimeError(why)


def install(
    word: str, call: str = "http:inventory.acme.internal", **fault: Any
) -> tuple[Sink, Counting]:
    """Start a run with this fault on every call. Return its record and its budget."""
    sink, budget = Sink(), Counting()
    plan = make_plan((Fault(call, word, "always", **fault),), budget=1.0)
    run = state.RunState(plan, sink, [])
    state.install(run)
    context = http_gate.Context(run, budget, sink, never_stopped)
    for name, module in LIBRARIES.items():
        http_gate.patch(module, context, name)
    return sink, budget


def send(library: str, sync: bool, method: str, url: str, body: object, sent: list[object]) -> None:
    """Send one request. A request that gets past the gate is added to sent."""
    module: Any = LIBRARIES[library]

    def answer(request: Any) -> Any:
        sent.append(request)
        return module.Response(200, json={"choices": []})

    async def send_async() -> None:
        async with module.AsyncClient(transport=module.MockTransport(answer)) as client:
            await client.request(method, url, json=body)

    if sync:
        with module.Client(transport=module.MockTransport(answer)) as client:
            client.request(method, url, json=body)
    else:
        asyncio.run(send_async())


def errors_under(error: BaseException) -> list[BaseException]:
    """The errors that led to this one, nearest first."""
    errors: list[BaseException] = []
    below = error.__cause__ or error.__context__
    while below is not None:
        errors.append(below)
        below = below.__cause__ or below.__context__
    return errors


@pytest.mark.parametrize("library", LIBRARIES)
@pytest.mark.parametrize(
    ("fault", "sync", "error_name", "message", "system_errors"),
    [
        ("refused", True, "ConnectError", str(REFUSED), [REFUSED]),
        ("refused", False, "ConnectError", str(ALL_FAILED), [ALL_FAILED, REFUSED]),
        ("reset", True, "ReadError", str(RESET), [RESET]),
        ("reset", False, "ReadError", "", [anyio.BrokenResourceError(), RESET]),
        ("dns", True, "ConnectError", str(UNKNOWN_HOST), [UNKNOWN_HOST]),
        ("dns", False, "ConnectError", str(UNKNOWN_HOST), [UNKNOWN_HOST]),
    ],
    ids=["refused sync", "refused async", "reset sync", "reset async", "dns sync", "dns async"],
)
def test_the_agent_gets_the_error_of_a_real_failed_connection(
    gated: None,
    fault: str,
    sync: bool,
    error_name: str,
    message: str,
    system_errors: list[Exception],
    library: str,
) -> None:
    sink, _ = install(fault)
    sent: list[object] = []
    with pytest.raises(Exception) as caught:
        send(library, sync, "GET", WEB, None, sent)
    error = caught.value
    assert sent == []
    assert type(error) is getattr(LIBRARIES[library], error_name)
    assert str(error) == message

    core_error = getattr(CORE[library], error_name)
    assert type(error.__cause__) is core_error
    expected = [core_error(message), *system_errors]
    assert [repr(e) for e in errors_under(error)] == [repr(e) for e in expected]
    # Python prints this line for an error that was not raised from another one or from None.
    assert "During handling of" not in "".join(traceback.format_exception(error))

    [line] = sink.lines
    assert (line["action"], line["call"]) == ("fault", "http:inventory.acme.internal")
    assert str(line["error"]).split(":")[0] == error_name


def test_a_client_that_never_loaded_httpcore_gets_no_httpcore_error(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A team's own transport may not use httpcore, so its real errors never come from there."""
    monkeypatch.delitem(sys.modules, "httpcore2")
    install("refused")
    with pytest.raises(httpx2.ConnectError) as caught:
        send("httpx2", True, "GET", WEB, None, [])
    assert type(caught.value.__cause__) is ConnectionRefusedError
    assert "httpcore2" not in sys.modules  # the gate did not import it


def test_a_library_without_the_connection_error_gets_no_fault_and_a_warning(
    gated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(httpx2, "ConnectError")
    sink, _ = install("refused")
    sent: list[object] = []
    send("httpx2", True, "GET", WEB, None, sent)
    assert len(sent) == 1
    [warning, call] = sink.lines
    assert "lacks what Scrimmage builds faults and mocks from" in str(warning["message"])
    assert call["action"] == "real"


@pytest.mark.parametrize(("library", "sync"), PATHS, ids=PATH_IDS)
def test_a_connection_fault_on_a_model_call_reserves_and_costs_nothing(
    gated: None, library: str, sync: bool
) -> None:
    sink, budget = install("refused", "model")
    sent: list[object] = []
    with pytest.raises(LIBRARIES[library].ConnectError):
        send(library, sync, "POST", URL, BODY, sent)
    assert sent == []
    assert budget.asked == 0 and sink.settles == []
    [line] = sink.lines
    assert (line["kind"], line["action"]) == ("model", "fault")
    assert line.get("cost_usd", 0) == 0


@pytest.mark.parametrize("fault", ["refused", "reset", "dns"])
def test_the_openai_library_retries_a_failed_connection_twice(
    gated: None, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    # Do not wait between the attempts.
    monkeypatch.setattr(openai.OpenAI, "_calculate_retry_timeout", lambda *_: 0.0)
    sink, budget = install(fault, "model")
    sent: list[object] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, json={"choices": []})

    http_client = httpx2.Client(transport=httpx2.MockTransport(answer))
    api = openai.OpenAI(api_key="test", http_client=http_client)
    with pytest.raises(openai.APIConnectionError) as caught:
        api.chat.completions.create(
            model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}]
        )
    assert isinstance(caught.value.__cause__, httpx2.TransportError)
    assert [(line["action"], line["retry"]) for line in sink.lines] == [
        ("fault", 0),
        ("fault", 1),
        ("fault", 2),
    ]
    assert sent == []
    assert budget.asked == 0 and sink.settles == []
    assert [line.get("cost_usd", 0) for line in sink.lines] == [0, 0, 0]
