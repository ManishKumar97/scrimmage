"""A service run counts only if the agent's process used the plan that the runner made for it.

Both sides make a digest of their plan with the service token, and the runner compares them.
"""

import asyncio
import dataclasses
import hashlib
import hmac
import importlib.util
import json
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import EXAMPLE
from scrimmage import asgi_gate, protocol, runner
from scrimmage.config import Fault, Mock, ModelHost
from scrimmage.control import ControlServer
from scrimmage.plan import Plan
from scrimmage.prices import Rates
from test_service import Bench, bench

__all__ = ["bench"]  # the fixture, used by name

TOKEN = "a" * 64
PLAN = Plan(
    run="run-1",
    test="t",
    row="baseline",
    mocks=(Mock("tool:get_order", "shipped", None),),
    faults=(),
    tools=(),
    real=(),
    time_limit_s=30.0,
    service=True,
)
# Another value for each setting of a plan that the digest must cover.
DIGESTED: dict[str, Any] = {
    "run": "run-2",
    "test": "other",
    "row": "other",
    "mocks": (Mock("tool:get_order", "lost", None),),
    "faults": (Fault("tool:get_order", "timeout", "always"),),
    "tools": ("acme.tools:get_order",),
    "real": ("tool:get_order",),
    "time_limit_s": 60.0,
    "renames": (("acme.tools:get_order", "order"),),
    "model_hosts": (ModelHost("127.0.0.1", "openai"),),
    "budget_usd": 1.0,
    "reserve_output_tokens": 1,
    "max_reply_tokens": 1,
    "hold_output_tokens": 1,
    "prices": (("model", Rates(1.0, 2.0)),),
    "file_prices": (("openai", (("model", Rates(1.0, 2.0)),)),),
    "file_fees": (("openai", (("web_search", 0.01),)),),
    "service_tier": "flex",
    "children": True,
    "record": True,
    "probe": True,
    "service": False,
    "record_grace_s": 1.0,
    "background_real": ("tool:get_order",),
    "writes": ("tool:refund_order",),
    "evaluator": "acme.evaluator:evaluate",
}
# The run's age, the secret values and the run's own key stay out of the digest.
NOT_DIGESTED: dict[str, Any] = {"elapsed_s": 12.5, "scrub": ("secret",), "ids_key": "key"}
NEVER_SENT = {"unavailable"}

SECRET = "a-value-only-the-environment-holds"
TEST_WITH_A_SECRET = """
[[test]]
name     = "secret"
question = "Where is order 1234?"
expect   = ["shipped"]

[[test.mock]]
call    = "tool:get_order"
returns = "${ORDER_STATUS}, shipped"
"""


@pytest.fixture
def sent_plans(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, object]]:
    """The plan the runner made for each run, by the run's name."""
    plans: dict[str, dict[str, object]] = {}
    open_run = ControlServer.open_run

    def keep_plan(
        self: ControlServer, run: str, row: str, plan: dict[str, object], **options: Any
    ) -> Any:
        plans[run] = dict(plan)
        return open_run(self, run, row, plan, **options)

    monkeypatch.setattr(ControlServer, "open_run", keep_plan)
    return plans


def run_summaries(bench: Bench) -> dict[str, dict[str, Any]]:
    """The summary of each run, without the setup request's."""
    return {name: s for name, s in bench.summaries().items() if name.startswith("run-")}


def digest_with(**changes: Any) -> str:
    """The digest of PLAN with some settings changed, as the agent's process receives it."""
    sent = dataclasses.replace(PLAN, **changes).to_json()
    return protocol.plan_digest(TOKEN, Plan.from_json(sent).to_json())


def test_the_digest_covers_the_token_and_every_setting_of_the_plan() -> None:
    digest = digest_with()
    assert protocol.plan_digest("b" * 64, PLAN.to_json()) != digest
    for setting, value in DIGESTED.items():
        assert digest_with(**{setting: value}) != digest, setting
    for setting, value in NOT_DIGESTED.items():
        assert digest_with(**{setting: value}) == digest, setting

    # A new setting must be added to one of the lists above.
    settings = {field.name for field in dataclasses.fields(Plan)}
    assert settings == DIGESTED.keys() | NOT_DIGESTED.keys() | NEVER_SENT


@pytest.mark.slow
def test_parallel_runs_each_report_the_digest_of_their_own_plan(
    bench: Bench, sent_plans: dict[str, dict[str, object]]
) -> None:
    service = bench.start()
    code, output = bench.test(service.port, runs=8, parallel=4)
    assert code == 0, output

    summaries = run_summaries(bench)
    assert len(summaries) == 8
    token = bench.token_file.read_text()
    for name, summary in summaries.items():
        digest = protocol.plan_digest(token, sent_plans[name])
        assert summary["outcome"] == "answered"
        assert summary["plan_digest"] == digest
        assert summary["claimed_plan_digest"] == digest
        assert [summary["claimed_by"]["pid"]] == service.workers()


@pytest.mark.slow
def test_a_run_whose_state_changed_its_plan_is_an_infrastructure_error(
    bench: Bench, sent_plans: dict[str, dict[str, object]]
) -> None:
    service = bench.start(SCRIMMAGE_TEST_CHANGE_PLAN="1")
    code, output = bench.test(service.port)
    assert code == 3, output
    assert output.count(runner.PLAN_CHANGED) == 1

    [(name, summary)] = run_summaries(bench).items()
    digest = protocol.plan_digest(bench.token_file.read_text(), sent_plans[name])
    assert summary["outcome"] == "infrastructure error"
    assert summary["plan_digest"] == digest
    assert summary["claimed_plan_digest"] not in (digest, None)
    assert [line["notice"] for line in bench.lines(name) if "notice" in line] == ["plan_changed"]


@pytest.mark.slow
def test_a_claimed_runs_last_batch_with_no_digest_is_refused(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    receive = ControlServer._records  # pyright: ignore[reportPrivateUsage]

    def receive_without_digest(self: ControlServer, body: bytes) -> tuple[int, dict[str, object]]:
        batch = json.loads(body)
        batch.pop("plan_digest", None)
        return receive(self, json.dumps(batch).encode())

    monkeypatch.setattr(ControlServer, "_records", receive_without_digest)
    service = bench.start()
    code, output = bench.test(service.port, wait=2.0)  # the runner waits this long for the batch
    assert code == 3, output

    [summary] = run_summaries(bench).values()
    assert summary["outcome"] == "infrastructure error"
    assert summary["claimed_plan_digest"] is None


@pytest.mark.slow
def test_the_stored_digest_does_not_reveal_a_scrubbed_value(
    bench: Bench, sent_plans: dict[str, dict[str, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Someone who reads the record and guesses the secret cannot confirm the guess."""
    monkeypatch.setenv("ORDER_STATUS", SECRET)
    service = bench.start()
    bench.test(service.port, tests=TEST_WITH_A_SECRET)

    [name] = [name for name in run_summaries(bench) if sent_plans[name]["test"] == "secret"]
    plan = {k: v for k, v in sent_plans[name].items() if k not in NOT_DIGESTED}
    right_guess = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert SECRET in right_guess

    stored = bench.summaries()[name]["plan_digest"]
    assert stored != hashlib.sha256(right_guess.encode()).hexdigest()
    token = bench.token_file.read_text()
    assert stored == hmac.new(token.encode(), right_guess.encode(), hashlib.sha256).hexdigest()


def test_the_example_app_cannot_change_a_plan_that_has_no_mock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The example app's switch that changes a plan must not do nothing in silence."""
    spec = importlib.util.spec_from_file_location("plan_seam", EXAMPLE / "acme" / "plan_seam.py")
    assert spec is not None and spec.loader is not None
    plan_seam = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan_seam)

    async def claimed(gate: Any, name: str) -> Any:
        return SimpleNamespace(plan=dataclasses.replace(PLAN, mocks=())), None

    monkeypatch.setattr(asgi_gate, "claimed", claimed)
    monkeypatch.setenv(plan_seam.ENV, "1")
    plan_seam.install()
    gate: Any = None
    with pytest.raises(RuntimeError, match="needs a plan with a mock"):
        asyncio.run(asgi_gate.claimed(gate, "run-1"))
