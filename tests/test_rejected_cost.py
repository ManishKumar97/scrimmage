"""A reply that is an error the provider does not bill settles at nothing.

OpenAI and Anthropic bill a request by the usage in its reply, and send none with a 4xx or a
5xx. So such a reply costs $0, says why, and gives its hold back. A reply that carries a usage
block is priced from it, whatever its status."""

import asyncio
import json
from typing import Any

import httpx2
import pytest

from scrimmage.prices import Rates
from test_http_gate import Budget, gated, install, make_plan

__all__ = ["gated"]  # the fixture, used by name

MODEL = "model-x"
RATES = Rates(3.0, 15.0)  # dollars per million tokens
PATHS = {
    "chat": ("https://api.openai.com/v1/chat/completions", {"messages": []}),
    "responses": ("https://api.openai.com/v1/responses", {"input": "hi"}),
    "anthropic": ("https://api.anthropic.com/v1/messages", {"messages": [], "max_tokens": 50}),
}
USAGE = {
    "chat": {"prompt_tokens": 1000, "completion_tokens": 10},
    "responses": {"input_tokens": 1000, "output_tokens": 10},
    "anthropic": {"input_tokens": 1000, "output_tokens": 10},
}
ERROR = {"error": {"message": "`temperature` is deprecated for this model"}}
PRICED = (1000 * 3.0 + 10 * 15.0) / 1e6
MODES = ["sync", "async", "sync_stream", "async_stream"]


def call(
    api: str, mode: str, status: int, reply: dict[str, Any]
) -> tuple[dict[str, Any], list[tuple[int, float]]]:
    sink, _ = install(make_plan(budget=100.0, prices=((MODEL, RATES),)), Budget(limit=100.0))
    url, extra = PATHS[api]
    body = json.dumps({"model": MODEL, **extra}).encode()

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json=reply)

    transport = httpx2.MockTransport(answer)
    if mode == "sync":
        httpx2.Client(transport=transport).post(url, content=body)
    elif mode == "sync_stream":
        with httpx2.Client(transport=transport).stream("POST", url, content=body) as r:
            r.read()
    else:

        async def go() -> None:
            async with httpx2.AsyncClient(transport=transport) as c:
                if mode == "async":
                    await c.post(url, content=body)
                else:
                    async with c.stream("POST", url, content=body) as r:
                        await r.aread()

        asyncio.run(go())
    model_lines = [x for x in sink.lines if x.get("kind") == "model"]
    assert len(model_lines) == 1
    return model_lines[0], sink.settles


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500, 529])
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("api", PATHS)
def test_a_rejected_call_settles_at_nothing_and_says_why(
    gated: None, api: str, mode: str, status: int
) -> None:
    line, settles = call(api, mode, status, ERROR)
    assert line["status"] == status
    assert line["cost_usd"] == 0.0
    assert line["cost_estimated"] is False
    assert line["not_billed"] == "rejected"
    assert line["tokens"] == {"input": 0, "output": 0, "cached": 0}
    assert [usd for _, usd in settles] == [0.0]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("api", PATHS)
def test_an_error_that_carries_usage_is_priced_from_it(gated: None, api: str, mode: str) -> None:
    line, settles = call(api, mode, 500, {"error": {"message": "late"}, "usage": USAGE[api]})
    assert line["cost_usd"] == pytest.approx(PRICED)
    assert line["cost_estimated"] is False
    assert "not_billed" not in line
    assert [usd for _, usd in settles] == [pytest.approx(PRICED)]


def test_a_success_with_no_usage_is_still_an_estimate(gated: None) -> None:
    line, settles = call("chat", "sync", 200, {"choices": []})
    assert line["cost_estimated"] is True
    assert line["cost_usd"] and settles[0][1] > 0
    assert "not_billed" not in line
