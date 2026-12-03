"""A model call through requests or urllib3 is refused: only the provider's SDK and httpx are
budgeted, so a call sent another way would run with no budget and no checks at all."""

from collections.abc import Iterator
from typing import Any

import pytest
import requests
import urllib3
import urllib3.connectionpool

from fakes.web_server import Web
from scrimmage import http_gate, state, urllib3_gate
from scrimmage.config import ModelHost
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from test_urllib3_gate import ORIGINAL, POOL, Sink

CHAT = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}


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


def gate(real: tuple[str, ...] = (), hosts: tuple[ModelHost, ...] = ()) -> Sink:
    POOL._make_request = ORIGINAL  # type: ignore[method-assign]
    sink = Sink()
    plan = Plan("r", "t", "row", (), (), (), real, 60.0, model_hosts=hosts)
    run = state.RunState(plan, sink, [])
    state.install(run)
    ctx = http_gate.Context(run, None, sink, lambda message: None)  # type: ignore[arg-type]
    urllib3_gate.patch(urllib3.connectionpool, ctx)
    return sink


@pytest.mark.parametrize("kind", ["requests", "urllib3"])
def test_a_post_to_a_listed_model_host_is_refused_as_a_setup_mistake(web: Web, kind: str) -> None:
    sink = gate(hosts=(ModelHost("127.0.0.1", "openai"),))
    url = web.url("/v1/chat/completions")
    with pytest.raises(ScrimmageRefused, match="model call sent through") as caught:
        if kind == "requests":
            requests.post(url, json=CHAT, timeout=5)
        else:
            urllib3.PoolManager().request("POST", url, json=CHAT, timeout=5)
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
        requests.post(web.url("/v1/embeddings"), json={"input": "x"}, timeout=5)
    assert [x["reason"] for x in sink.calls()] == ["unbudgeted_client"]


def test_a_plain_read_on_a_model_host_runs_as_a_web_read_does(web: Web) -> None:
    sink = gate(hosts=(ModelHost("127.0.0.1", "openai"),))
    assert requests.get(web.url("/v1/files"), timeout=5).status_code == 200
    assert [(x["call"], x["action"]) for x in sink.calls()] == [("http:127.0.0.1", "real")]


def test_a_model_path_on_a_host_that_is_not_listed_keeps_the_notice_and_the_web_rule(
    web: Web,
) -> None:
    sink = gate(real=("http:127.0.0.1 POST /v1/chat/completions",))
    assert requests.post(web.url("/v1/chat/completions"), json=CHAT, timeout=5).status_code == 200
    assert [h.method for h in web.hits] == ["POST"]
    notices: list[Any] = [x for x in sink.lines if x.get("notice") == "model_path"]
    assert len(notices) == 1 and "model_hosts" in notices[0]["message"]


def test_a_model_path_on_a_host_that_is_not_listed_and_not_real_is_a_refused_write(
    web: Web,
) -> None:
    sink = gate()
    with pytest.raises(ScrimmageRefused):
        requests.post(web.url("/v1/chat/completions"), json=CHAT, timeout=5)
    assert [x["reason"] for x in sink.calls()] == ["web_write"]
    assert web.hits == []
