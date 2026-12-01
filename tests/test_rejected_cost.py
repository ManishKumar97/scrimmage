"""A reply the provider refused before the model ran settles at nothing.

Providers do not bill a request they refused before the model ran: a bad key, a missing model,
a request that is invalid, a rate limit. Anything else stays an estimate, because the model may
have run: a 400 sent after it generated, a 5xx, a timeout, a stream that fails after a 200. A
reply that carries a usage block is priced from it, whatever its status."""

import asyncio
import io
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest

from report_cases import AGENT, FOLDER, FakeRunner, load
from report_cases import run as a_run
from scrimmage import plan
from scrimmage.config import ModelHost
from scrimmage.prices import Rates
from scrimmage.runner import build_report, print_report, report_json
from test_http_gate import Budget, gated, install, make_plan

__all__ = ["gated"]  # the fixture, used by name

FIXTURES = Path(__file__).parent / "fixtures" / "openai"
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


def openai_error(
    code: str | None, message: str = "bad", kind: str = "invalid_request_error"
) -> dict[str, Any]:
    return {"error": {"message": message, "type": kind, "param": None, "code": code}}


ANTHROPIC_400 = {"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}
# What each API answers with when it refused the request before the model ran.
REFUSALS = {
    "chat": openai_error("invalid_value"),
    "responses": openai_error("context_length_exceeded"),
    "anthropic": ANTHROPIC_400,
}
# The chat 400 OpenAI sends after it generated, when the output hit its limit.
TRUNCATED = json.loads((FIXTURES / "real_chat_tool_call_truncated.json").read_text())["body"]
FAILED_STREAM = (
    b'event: response.failed\ndata: {"type":"response.failed","response":{"status":"failed"}}\n\n'
)
ERROR_EVENT = (
    b'event: error\ndata: {"type":"error","error":{"type":"overloaded_error","message":"x"}}\n\n'
)


def call(
    api: str,
    mode: str,
    status: int,
    reply: dict[str, Any] | bytes,
    *,
    url: str | None = None,
    listed: tuple[ModelHost, ...] | None = None,
) -> tuple[dict[str, Any], list[tuple[int, float]]]:
    more: dict[str, Any] = {} if listed is None else {"model_hosts": listed}
    plan_ = make_plan(budget=100.0, prices=((MODEL, RATES),), **more)
    sink, _ = install(plan_, Budget(limit=100.0))
    known, extra = PATHS[api]
    url = url or known
    body = json.dumps({"model": MODEL, **extra}).encode()

    def answer(request: httpx2.Request) -> httpx2.Response:
        if isinstance(reply, bytes):
            return httpx2.Response(status, content=reply)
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


def assert_free(line: dict[str, Any], settles: list[tuple[int, float]]) -> None:
    assert line["cost_usd"] == 0.0
    assert line["cost_estimated"] is False
    assert line["not_billed"] == "rejected"
    assert line["tokens"] == {"input": 0, "output": 0, "cached": 0}
    assert [usd for _, usd in settles] == [0.0]


def assert_estimate(line: dict[str, Any], settles: list[tuple[int, float]]) -> None:
    assert line["cost_estimated"] is True
    assert line["cost_usd"] and line["cost_usd"] > 0
    assert "not_billed" not in line
    assert settles[0][1] == line["cost_usd"]


@pytest.mark.parametrize("status", [401, 403, 404, 413, 422, 429])
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("api", PATHS)
def test_a_refusal_before_the_model_ran_settles_at_nothing(
    gated: None, api: str, mode: str, status: int
) -> None:
    line, settles = call(api, mode, status, ERROR)
    assert line["status"] == status
    assert_free(line, settles)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("api", PATHS)
def test_a_400_that_names_the_request_invalid_settles_at_nothing(
    gated: None, api: str, mode: str
) -> None:
    assert_free(*call(api, mode, 400, REFUSALS[api]))


@pytest.mark.parametrize(
    "code", ["invalid_value", "context_length_exceeded", "integer_below_min_value"]
)
def test_the_openai_400_codes_that_count_as_refused(gated: None, code: str) -> None:
    assert_free(*call("chat", "sync", 400, openai_error(code)))


@pytest.mark.parametrize("status", [408, 499, 500, 502, 503, 504, 524, 529])
@pytest.mark.parametrize("api", PATHS)
def test_a_status_that_can_come_after_the_model_ran_stays_an_estimate(
    gated: None, api: str, status: int
) -> None:
    assert_estimate(*call(api, "sync", status, ERROR))


@pytest.mark.parametrize(
    "reply",
    [
        TRUNCATED,  # the real after-generation 400: invalid_request_error with no code
        openai_error(None, "worded some other way"),  # no code: not told apart from the above
        openai_error("max_output_tokens_reached"),
        openai_error("invalid_value", "the output limit was reached"),
        openai_error("invalid_value", kind="server_error"),
        {"error": {"message": "plain"}},
        b"<html>Bad Request</html>",
        b"[]",
        {"type": "error", "error": {"type": "overloaded_error", "message": "x"}},
        {"type": "error", "error": {"type": "invalid_request_error", "message": "output limit"}},
    ],
)
@pytest.mark.parametrize("api", ["chat", "anthropic"])
def test_a_400_that_cannot_be_told_from_one_after_generation_stays_an_estimate(
    gated: None, api: str, reply: Any
) -> None:
    assert_estimate(*call(api, "sync", 400, reply))


@pytest.mark.parametrize("status", [400, 429])
def test_a_gateway_in_model_hosts_keeps_its_errors_as_estimates(gated: None, status: int) -> None:
    url = "https://gateway.acme.internal/v1/chat/completions"
    assert_estimate(*call("chat", "sync", status, REFUSALS["chat"], url=url))


def test_a_built_in_host_listed_under_model_hosts_is_a_gateway(gated: None) -> None:
    listed = (ModelHost("api.openai.com", "openai"),)
    assert_estimate(*call("chat", "sync", 400, REFUSALS["chat"], listed=listed))


@pytest.mark.parametrize(
    "message", ["Output too long", "Could not finish the message because max_tokens was reached."]
)
def test_a_coded_400_that_speaks_of_the_output_stays_an_estimate(gated: None, message: str) -> None:
    assert_estimate(*call("chat", "sync", 400, openai_error("invalid_value", message)))


@pytest.mark.parametrize("api", ["chat", "responses"])
def test_an_anthropic_shaped_body_on_an_openai_host_stays_an_estimate(
    gated: None, api: str
) -> None:
    assert_estimate(*call(api, "sync", 400, ANTHROPIC_400))


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("api", PATHS)
def test_a_200_with_no_usage_stays_an_estimate(gated: None, api: str, mode: str) -> None:
    assert_estimate(*call(api, mode, 200, {"id": "x"}))


@pytest.mark.parametrize("mode", ["sync_stream", "async_stream"])
@pytest.mark.parametrize(
    ("api", "stream"), [("responses", FAILED_STREAM), ("anthropic", ERROR_EVENT)]
)
def test_a_stream_that_fails_after_a_200_stays_an_estimate(
    gated: None, api: str, mode: str, stream: bytes
) -> None:
    assert_estimate(*call(api, mode, 200, stream))


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("api", PATHS)
def test_an_error_that_carries_usage_is_priced_from_it(gated: None, api: str, mode: str) -> None:
    line, settles = call(api, mode, 429, {"error": {"message": "late"}, "usage": USAGE[api]})
    assert line["cost_usd"] == pytest.approx(PRICED)
    assert line["cost_estimated"] is False
    assert "not_billed" not in line
    assert [usd for _, usd in settles] == [pytest.approx(PRICED)]


TEST = """
[[test]]
name     = "order-status"
question = "Where is order 1234?"
expect   = ["shipped"]
"""


def reported(refused: tuple[int, ...]) -> tuple[str, dict[str, object]]:
    cfg = load(AGENT + TEST)
    (row,) = plan.rows(cfg)
    results = [a_run(row, n, not_billed_calls=count) for n, count in enumerate(refused)]
    rep = build_report(cfg, results, FOLDER, FakeRunner())  # type: ignore[arg-type]
    out = io.StringIO()
    print_report(rep, out)
    return out.getvalue(), report_json(rep)


def test_the_report_counts_the_calls_not_billed_beside_the_cost() -> None:
    text, doc = reported((2, 0, 3))
    assert doc["not_billed_calls"] == 5
    lines = text.splitlines()
    cost = next(i for i, x in enumerate(lines) if x.startswith("model calls cost"))
    assert lines[cost + 1] == "5 model calls not billed: rejected before the model ran"


def test_one_call_not_billed_is_not_plural() -> None:
    text, _ = reported((1,))
    assert "\n1 model call not billed: rejected before the model ran\n" in text


def test_a_report_with_no_such_call_says_nothing_of_them() -> None:
    text, doc = reported((0, 0))
    assert "not_billed_calls" not in doc and "not billed" not in text
