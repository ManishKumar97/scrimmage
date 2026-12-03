"""A model call through aiohttp is refused: only the provider's SDK and httpx are budgeted, so a
call sent another way would run with no budget and no checks at all."""

import asyncio
from collections.abc import Iterator
from typing import Any

import aiohttp
import pytest

from fakes.web_server import Web
from scrimmage import aiohttp_gate, http_gate, state
from scrimmage.config import ModelHost
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from test_aiohttp_gate import ORIGINAL, SESSION, Sink, send

CHAT = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}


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


def gate(real: tuple[str, ...] = (), hosts: tuple[ModelHost, ...] = ()) -> Sink:
    SESSION._request = ORIGINAL  # type: ignore[method-assign]
    sink = Sink()
    plan = Plan("r", "t", "row", (), (), (), real, 60.0, model_hosts=hosts)
    run = state.RunState(plan, sink, [])
    state.install(run)
    ctx = http_gate.Context(run, None, sink, lambda message: None)  # type: ignore[arg-type]
    aiohttp_gate.patch(aiohttp, ctx)
    return sink


def post(url: str, body: Any) -> None:
    async def go() -> None:
        async with aiohttp.ClientSession() as s, s.post(url, json=body) as reply:
            await reply.read()

    asyncio.run(go())


def test_a_post_to_a_listed_model_host_is_refused_as_a_setup_mistake(web: Web) -> None:
    sink = gate(hosts=(ModelHost("127.0.0.1", "openai"),))
    with pytest.raises(ScrimmageRefused, match="model call sent through") as caught:
        post(web.url("/v1/chat/completions"), CHAT)
    assert "aiohttp" in str(caught.value) and "provider's SDK or httpx" in str(caught.value)
    assert web.hits == []
    (line,) = sink.calls()
    assert (line["call"], line["action"], line["reason"]) == (
        "model:openai",
        "refused",
        "unbudgeted_client",
    )
    assert line["by_config"] is True and line["mistake"]


def test_a_read_of_a_listed_model_host_is_refused_too_since_no_call_runs_unbudgeted(
    web: Web,
) -> None:
    sink = gate(hosts=(ModelHost("127.0.0.1", "openai"),))
    with pytest.raises(ScrimmageRefused):
        post(web.url("/v1/embeddings"), {"input": "x"})
    assert [x["reason"] for x in sink.calls()] == ["unbudgeted_client"]


def test_a_plain_read_on_a_model_host_runs_as_a_web_read_does(web: Web) -> None:
    sink = gate(hosts=(ModelHost("127.0.0.1", "openai"),))
    assert send("GET", web.url("/v1/files"))[0] == 200
    assert [(x["call"], x["action"]) for x in sink.calls()] == [("http:127.0.0.1", "real")]


def test_a_model_path_on_a_host_that_is_not_listed_keeps_the_notice_and_the_web_rule(
    web: Web,
) -> None:
    sink = gate(real=("http:127.0.0.1 POST /v1/chat/completions",))
    post(web.url("/v1/chat/completions"), CHAT)
    assert [h.method for h in web.hits] == ["POST"]
    notices: list[Any] = [x for x in sink.lines if x.get("notice") == "model_path"]
    assert len(notices) == 1 and "model_hosts" in notices[0]["message"]


def test_a_model_path_on_a_host_that_is_not_listed_and_not_real_is_a_refused_write(
    web: Web,
) -> None:
    sink = gate()
    with pytest.raises(ScrimmageRefused):
        post(web.url("/v1/chat/completions"), CHAT)
    assert [x["reason"] for x in sink.calls()] == ["web_write"]
    assert web.hits == []
