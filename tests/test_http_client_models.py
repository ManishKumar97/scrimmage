"""A model call through urllib.request or http.client is refused: only the provider's SDK and
httpx are budgeted, so a call sent another way would run with no budget and no checks at all."""

import http.client
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest

from fakes.web_server import Web
from scrimmage import http_client_gate, http_gate, state
from scrimmage.config import ModelHost
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from test_http_client_gate import HANDLER, ORIGINAL, Sink, restore

CHAT = b'{"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}'
del HANDLER, ORIGINAL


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


def gate(real: tuple[str, ...] = (), hosts: tuple[ModelHost, ...] = ()) -> Sink:
    restore()
    sink = Sink()
    plan = Plan("r", "t", "row", (), (), (), real, 60.0, model_hosts=hosts)
    run = state.RunState(plan, sink, [])
    state.install(run)
    ctx = http_gate.Context(run, None, sink, lambda message: None)  # type: ignore[arg-type]
    http_client_gate.patch(http.client, ctx)
    http_client_gate.patch_urllib(urllib.request)
    return sink


def post(kind: str, url: str, body: bytes) -> None:
    if kind == "urllib.request":
        request = urllib.request.Request(url, body, method="POST")
        with urllib.request.urlopen(request, timeout=5) as reply:
            reply.read()
        return
    host, _, port = url.removeprefix("http://").partition("/")[0].partition(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=5)
    try:
        conn.request("POST", "/" + url.removeprefix("http://").partition("/")[2], body)
    finally:
        conn.close()


KINDS = pytest.mark.parametrize("kind", ["urllib.request", "http.client"])


@KINDS
def test_a_post_to_a_listed_model_host_is_refused_as_a_setup_mistake(web: Web, kind: str) -> None:
    sink = gate(hosts=(ModelHost("127.0.0.1", "openai"),))
    with pytest.raises(ScrimmageRefused, match="model call sent through") as caught:
        post(kind, web.url("/v1/chat/completions"), CHAT)
    assert kind in str(caught.value) and "provider's SDK or httpx" in str(caught.value)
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
        post("urllib.request", web.url("/v1/embeddings"), b'{"input": "x"}')
    assert [x["reason"] for x in sink.calls()] == ["unbudgeted_client"]


def test_a_plain_read_on_a_model_host_runs_as_a_web_read_does(web: Web) -> None:
    sink = gate(hosts=(ModelHost("127.0.0.1", "openai"),))
    with urllib.request.urlopen(web.url("/v1/files"), timeout=5) as reply:
        assert reply.status == 200
        reply.read()
    assert [(x["call"], x["action"]) for x in sink.calls()] == [("http:127.0.0.1", "real")]


def test_a_model_path_on_a_host_that_is_not_listed_keeps_the_notice_and_the_web_rule(
    web: Web,
) -> None:
    sink = gate(real=("http:127.0.0.1 POST /v1/chat/completions",))
    post("urllib.request", web.url("/v1/chat/completions"), CHAT)
    assert [h.method for h in web.hits] == ["POST"]
    notices: list[Any] = [x for x in sink.lines if x.get("notice") == "model_path"]
    assert len(notices) == 1 and "model_hosts" in notices[0]["message"]


def test_a_model_path_on_a_host_that_is_not_listed_and_not_real_is_a_refused_write(
    web: Web,
) -> None:
    sink = gate()
    with pytest.raises(ScrimmageRefused):
        post("urllib.request", web.url("/v1/chat/completions"), CHAT)
    assert [x["reason"] for x in sink.calls()] == ["web_write"]
    assert web.hits == []
