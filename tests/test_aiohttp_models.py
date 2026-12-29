"""A model call through aiohttp is refused, because Scrimmage could not budget or check it."""

import aiohttp
import pytest

from fakes.web_server import Web
from scrimmage import aiohttp_gate, http_gate, state
from scrimmage.config import ModelHost
from scrimmage.errors import ScrimmageRefused
from scrimmage.plan import Plan
from test_aiohttp_gate import Sink, clean, send, web

__all__ = ["clean", "web"]  # the fixtures, used by name

CHAT = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}
MODEL_HOST = ModelHost("127.0.0.1", "openai")


def gate(real: tuple[str, ...] = (), model_hosts: tuple[ModelHost, ...] = ()) -> Sink:
    """Start a run in this process and gate aiohttp."""
    sink = Sink()
    plan = Plan("r", "t", "row", (), (), (), real, 60.0, model_hosts=model_hosts)
    run = state.RunState(plan, sink, [])
    state.install(run)
    ctx = http_gate.Context(run, None, sink, lambda message: None)  # type: ignore[arg-type]
    aiohttp_gate.patch(aiohttp, ctx)
    return sink


@pytest.mark.parametrize(
    ("path", "call"),
    [("/v1/chat/completions", "model:openai"), ("/v1/embeddings", "model:openai/embeddings")],
)
def test_a_post_to_a_listed_model_host_is_refused_as_a_setup_mistake(
    web: Web, path: str, call: str
) -> None:
    sink = gate(model_hosts=(MODEL_HOST,))
    with pytest.raises(ScrimmageRefused, match="model call sent through aiohttp") as refusal:
        send("POST", web.url(path), json=CHAT)
    assert "send it through the provider's SDK or httpx" in str(refusal.value)
    assert web.hits == []
    (line,) = sink.calls()
    assert (line["call"], line["action"]) == (call, "refused")
    assert line["reason"] == "unbudgeted_client"
    assert line["by_config"] is True
    assert line["mistake"]


def test_a_get_to_a_listed_model_host_runs(web: Web) -> None:
    sink = gate(model_hosts=(MODEL_HOST,))
    assert send("GET", web.url("/v1/files"))[0] == 200
    assert [(line["call"], line["action"]) for line in sink.calls()] == [("http:127.0.0.1", "real")]


def test_a_real_post_to_a_model_path_says_it_was_not_budgeted(web: Web) -> None:
    sink = gate(real=("http:127.0.0.1 POST /v1/chat/completions",))
    send("POST", web.url("/v1/chat/completions"), json=CHAT)
    assert [hit.method for hit in web.hits] == ["POST"]
    (notice,) = [line for line in sink.lines if line.get("notice") == "model_path"]
    assert "never budgeted" in notice["message"]
    assert "model_hosts" in notice["message"]
