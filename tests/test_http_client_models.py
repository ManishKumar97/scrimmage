"""A model call through urllib.request or http.client is refused, because it has no budget."""

import http.client
import urllib.request

import pytest

from fakes.web_server import Web
from scrimmage import http_client_gate, state
from scrimmage.config import ModelHost
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from test_http_client_gate import (
    LOCAL,
    Send,
    Sink,
    clean,
    context_for,
    gate,
    restore,
    web,
    with_http_client,
    with_urllib,
)

__all__ = ["clean", "web"]  # the fixtures, used by name

CHAT = b'{"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}'


def gate_with_model_host() -> Sink:
    """Start a run that lists the fake server under model_hosts."""
    restore()
    sink = Sink()
    hosts = (ModelHost("127.0.0.1", "openai"),)
    plan = Plan("r", "t", "row", (), (), (), (), 60.0, model_hosts=hosts)
    state.install(state.RunState(plan, sink, []))
    http_client_gate.patch(http.client, context_for(sink))
    http_client_gate.patch_urllib(urllib.request)
    return sink


@pytest.mark.parametrize(
    ("send", "library"), [(with_urllib, "urllib.request"), (with_http_client, "http.client")]
)
@pytest.mark.parametrize(
    ("path", "body", "call"),
    [
        ("/v1/chat/completions", CHAT, "model:openai"),
        ("/v1/embeddings", b'{"input": "x"}', "model:openai/embeddings"),
    ],
)
def test_a_post_to_a_listed_model_host_is_refused_as_a_setup_mistake(
    web: Web, send: Send, library: str, path: str, body: bytes, call: str
) -> None:
    sink = gate_with_model_host()
    with pytest.raises(ScrimmageRefused, match=f"model call sent through {library}, ") as refusal:
        send("POST", web.url(path), body)
    assert "send it through the provider's SDK or httpx" in str(refusal.value)
    assert web.hits == []
    (line,) = sink.calls()
    assert (line["call"], line["action"]) == (call, "refused")
    assert line["reason"] == "unbudgeted_client"
    assert line["by_config"] is True
    assert line["mistake"]


def test_a_plain_read_on_a_model_host_runs_as_a_web_read_does(web: Web) -> None:
    sink = gate_with_model_host()
    assert with_urllib("GET", web.url("/v1/files"))[0] == 200
    assert [(line["call"], line["action"]) for line in sink.calls()] == [(LOCAL, "real")]


def test_a_model_path_on_an_unlisted_host_follows_the_web_rules(web: Web) -> None:
    url = web.url("/v1/chat/completions")
    sink = gate()
    with pytest.raises(ScrimmageRefused):
        with_urllib("POST", url, CHAT)
    assert web.hits == []
    assert [line["reason"] for line in sink.calls()] == ["web_write"]

    # A test that lists the call under real gets it, and a notice about model_hosts.
    sink = gate(real=(f"{LOCAL} POST /v1/chat/completions",))
    assert with_urllib("POST", url, CHAT)[0] == 200
    assert [hit.method for hit in web.hits] == ["POST"]
    [notice] = [line for line in sink.lines if line.get("notice") == "model_path"]
    assert "model_hosts" in notice["message"]
