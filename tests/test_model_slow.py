"""Tests of the slow fault on a model call. The delay comes first, then the real call."""

import asyncio
import threading
from collections.abc import Iterator

import httpx2
import openai
import pytest

from model_gate import GUARD, URL, Gate, Provider, ask, guard
from scrimmage import state
from scrimmage.config import Fault
from scrimmage.errors import ScrimmageStopped

REAL_REPLY = "unsafe\nS14"


@pytest.fixture(autouse=True)
def gated() -> Iterator[None]:
    yield
    state.install(None)


def slow_gate(seconds: str, when: str = "always") -> tuple[Gate, Provider]:
    gate = Gate(Fault("model", f"slow {seconds}", when, model=GUARD))
    return gate, Provider(gate.events)


def test_slow_sends_the_real_call_after_the_delay() -> None:
    gate, provider = slow_gate("0.3s")
    assert ask(guard(provider)) == REAL_REPLY
    assert gate.events == ["reserve", "sent"]
    line = gate.line
    assert (line["action"], line["under"]) == ("fault", "real")
    assert line["fault"] == {"do": "slow 0.3s", "when": "always", "n": 1}
    assert line["slowed_ms"] >= 290
    assert "cut_by" not in line
    assert line["cost_usd"] > 0


def test_slow_past_the_clients_timeout_raises_its_error_and_sends_and_holds_nothing() -> None:
    gate, provider = slow_gate("30s")
    with pytest.raises(openai.APITimeoutError):
        ask(guard(provider, timeout=0.3))
    assert gate.events == []
    assert gate.sink.settles == []
    line = gate.line
    assert (line["action"], line["cut_by"]) == ("fault", "client timeout")
    assert line["error"] == "ReadTimeout: The read operation timed out"
    assert 250 <= line["slowed_ms"] < 20000


def test_first_1_slows_only_the_first_attempt() -> None:
    gate, provider = slow_gate("30s", "first 1")
    client = guard(provider, timeout=0.3).with_options(max_retries=2)
    assert ask(client) == REAL_REPLY
    assert [(x["action"], x["retry"]) for x in gate.sink.lines] == [("fault", 0), ("real", 1)]
    assert len(provider.sent) == 1


def test_requests_1_slows_every_attempt_of_the_first_request() -> None:
    gate, provider = slow_gate("30s", "requests 1")
    client = guard(provider, timeout=0.3).with_options(max_retries=2)
    with pytest.raises(openai.APITimeoutError):
        ask(client)
    assert provider.sent == []
    assert ask(client) == REAL_REPLY
    *slowed, real = gate.sink.lines
    assert [(x["action"], x["cut_by"], x["retry"], x["fault"]["n"]) for x in slowed] == [
        ("fault", "client timeout", 0, 1),
        ("fault", "client timeout", 1, 1),
        ("fault", "client timeout", 2, 1),
    ]
    assert (real["action"], real["retry"]) == ("real", 0)


def test_slow_on_an_async_call_lets_other_work_go_on() -> None:
    gate, provider = slow_gate("0.5s")
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.01)

    async def ask_while_ticking() -> str | None:
        ticking = asyncio.create_task(tick())
        http = openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(provider))
        async with openai.AsyncOpenAI(base_url=URL, api_key="k", http_client=http) as client:
            reply = await client.chat.completions.create(
                model=GUARD, messages=[{"role": "user", "content": "x"}]
            )
        ticking.cancel()
        return reply.choices[0].message.content

    assert asyncio.run(ask_while_ticking()) == REAL_REPLY
    assert ticks >= 5
    assert gate.events == ["reserve", "sent"]


def test_slow_ends_when_the_run_is_stopped() -> None:
    gate, provider = slow_gate("30s")

    class StopOnceWaiting(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            gate.run.stop_open()
            return super().wait(timeout)

    gate.run.stopped = StopOnceWaiting()
    with pytest.raises(ScrimmageStopped):
        ask(guard(provider))
    assert gate.events == []
    assert gate.line["cut_by"] == "run stopped"
