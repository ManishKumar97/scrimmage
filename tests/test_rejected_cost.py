"""Tests of what a failed model call costs.

A provider does not bill a request it refused before the model ran, so that call costs nothing.
Any other failure may be billed, so its cost is estimated.
"""

import io
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest

import report_cases
from scrimmage import plan
from scrimmage.config import ModelHost
from scrimmage.prices import Rates
from scrimmage.runner import build_report, print_report, report_json
from test_http_gate import GATEWAY, Budget, client, gated, install, make_plan, post_async

__all__ = ["gated"]  # pytest finds this fixture by its name

FIXTURES = Path(__file__).parent / "fixtures" / "openai"
OPENAI = "https://api.openai.com/v1/chat/completions"
RESPONSES = "https://api.openai.com/v1/responses"
ANTHROPIC = "https://api.anthropic.com/v1/messages"
MODEL = "model-x"
ERROR = b'{"error": {"message": "no"}}'


def openai_error(
    message: str, code: str | None = "invalid_value", kind: str = "invalid_request_error"
) -> bytes:
    return json.dumps({"error": {"message": message, "type": kind, "code": code}}).encode()


def anthropic_error(message: str, kind: str = "invalid_request_error") -> bytes:
    return json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()


def saved_error(name: str) -> bytes:
    return json.dumps(json.loads((FIXTURES / name).read_text())["body"]).encode()


def call_model(
    url: str, status: int, reply: bytes, **settings: Any
) -> tuple[dict[str, object], float]:
    """Make one call. Return its line in the record and the dollars taken from the budget."""
    prices = ((MODEL, Rates(3.0, 15.0)),)
    sink, _ = install(make_plan(budget=100.0, prices=prices, **settings), Budget(limit=100.0))
    request = {"model": MODEL, "messages": [], "max_tokens": 50}
    client(lambda _: httpx2.Response(status, content=reply)).post(url, json=request)
    [line] = sink.lines
    [(_, spent)] = sink.settles
    return line, spent


@pytest.mark.parametrize(
    ("url", "status", "reply"),
    [
        (url, status, ERROR)
        for url in (OPENAI, ANTHROPIC)
        for status in (401, 403, 404, 413, 422, 429)
    ]
    + [
        (OPENAI, 400, saved_error("real_error_context_length.json")),
        (ANTHROPIC, 400, anthropic_error("messages: field required")),
    ],
)
def test_a_request_refused_before_the_model_ran_costs_nothing(
    gated: None, url: str, status: int, reply: bytes
) -> None:
    line, spent = call_model(url, status, reply)
    assert line["status"] == status
    assert line["cost_usd"] == spent == 0
    assert line["cost_estimated"] is False
    assert line["not_billed"] == "rejected"
    assert line["tokens"] == {"input": 0, "output": 0, "cached": 0}


def test_a_refused_async_call_costs_nothing(gated: None) -> None:
    sink, _ = install(make_plan(budget=100.0), Budget(limit=100.0))
    post_async(lambda _: httpx2.Response(429, content=ERROR))
    assert sink.settles == [(1, 0.0)]
    assert sink.lines[0]["not_billed"] == "rejected"


@pytest.mark.parametrize(
    ("url", "status", "reply"),
    [
        (url, status, ERROR)
        for url in (OPENAI, ANTHROPIC)
        for status in (408, 499, 500, 502, 503, 504, 524, 529)
    ]
    # A 400 can come after the model wrote its answer, and then it is billed.
    + [
        (OPENAI, 400, saved_error("real_chat_tool_call_truncated.json")),
        (OPENAI, 400, openai_error("bad request", code=None)),
        (OPENAI, 400, openai_error("bad request", code="max_output_tokens_reached")),
        (OPENAI, 400, openai_error("Output too long")),
        (OPENAI, 400, openai_error("max_tokens was reached")),
        (OPENAI, 400, openai_error("Could not finish the message")),
        (OPENAI, 400, openai_error("bad request", kind="server_error")),
        (OPENAI, 400, anthropic_error("bad request")),
        (ANTHROPIC, 400, anthropic_error("Output too long")),
        (ANTHROPIC, 400, anthropic_error("max_tokens was reached")),
        (ANTHROPIC, 400, anthropic_error("Could not finish the message")),
        (ANTHROPIC, 400, anthropic_error("bad request", kind="overloaded_error")),
        (ANTHROPIC, 400, openai_error("bad request")),
    ]
    + [
        (url, 400, reply)
        for url in (OPENAI, ANTHROPIC)
        for reply in (ERROR, b"<html>Bad Request</html>", b"[]")
    ]
    # The model started, and the reply holds no token counts.
    + [
        (OPENAI, 200, b'{"id": "x"}'),
        (
            RESPONSES,
            200,
            b'data: {"type": "response.failed", "response": {"status": "failed"}}\n\n',
        ),
        (ANTHROPIC, 200, b"event: error\ndata: " + anthropic_error("x", "overloaded_error")),
    ],
)
def test_a_call_the_provider_may_bill_is_estimated(
    gated: None, url: str, status: int, reply: bytes
) -> None:
    line, spent = call_model(url, status, reply)
    assert spent > 0
    assert line["cost_usd"] == spent
    assert line["cost_estimated"] is True
    assert "not_billed" not in line


@pytest.mark.parametrize(
    ("url", "model_hosts"),
    [
        (GATEWAY, (ModelHost("gateway.acme.internal", "openai"),)),
        # Naming the provider's own host in the settings makes it a gateway.
        (OPENAI, (ModelHost("api.openai.com", "openai"),)),
    ],
)
def test_an_error_from_a_gateway_is_estimated(
    gated: None, url: str, model_hosts: tuple[ModelHost, ...]
) -> None:
    """A gateway has its own rules for what it bills."""
    line, spent = call_model(url, 429, ERROR, model_hosts=model_hosts)
    assert spent > 0
    assert line["cost_estimated"] is True
    assert "not_billed" not in line


@pytest.mark.parametrize(
    ("url", "usage"),
    [
        (OPENAI, {"prompt_tokens": 1000, "completion_tokens": 10}),
        (RESPONSES, {"input_tokens": 1000, "output_tokens": 10}),
        (ANTHROPIC, {"input_tokens": 1000, "output_tokens": 10}),
    ],
)
def test_an_error_with_token_counts_costs_those_tokens(
    gated: None, url: str, usage: dict[str, int]
) -> None:
    line, spent = call_model(url, 429, json.dumps({"error": {}, "usage": usage}).encode())
    assert line["cost_usd"] == spent == pytest.approx((1000 * 3 + 10 * 15) / 1_000_000)
    assert line["cost_estimated"] is False
    assert "not_billed" not in line


@pytest.mark.parametrize(
    ("calls_in_each_run", "total", "text"),
    [
        ((2, 0, 3), 5, "5 model calls not billed: rejected before the model ran"),
        ((1,), 1, "1 model call not billed: rejected before the model ran"),
        ((0, 0), None, None),
    ],
)
def test_the_report_counts_the_calls_that_were_not_billed(
    calls_in_each_run: tuple[int, ...], total: int | None, text: str | None
) -> None:
    settings = report_cases.load(report_cases.AGENT + report_cases.TEST)
    [row] = plan.rows(settings)
    results = [
        report_cases.run(row, number, not_billed_calls=calls)
        for number, calls in enumerate(calls_in_each_run)
    ]
    runner: Any = report_cases.FakeRunner()
    report = build_report(settings, results, report_cases.FOLDER, runner)
    output = io.StringIO()
    print_report(report, output)
    shown = [line for line in output.getvalue().splitlines() if "not billed" in line]
    assert shown == ([] if text is None else [text])
    assert report_json(report).get("not_billed_calls") == total
