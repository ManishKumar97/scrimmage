"""Tests of an agent behind the real NeMo Guardrails library, with a fake OpenAI server.

They hold what docs/guardrails.md says about NeMo.
"""

import importlib.util
from collections.abc import Callable
from typing import Any, cast

import pytest

from conftest import Project, Result
from fakes.openai_server import CHAT_PATH, FakeOpenAI, Guard, Obeys

pytestmark = [
    pytest.mark.slow,
    pytest.mark.needs_nemo,
    pytest.mark.skipif(
        importlib.util.find_spec("nemoguardrails") is None,
        reason="nemoguardrails is not installed; run uv sync --group nemo",
    ),
]

RAIL_MODEL, MAIN_MODEL = "gpt-4.1-mini", "gpt-4o-mini"
# Each call is a label, a model name and what Scrimmage did.
RAIL_CALL = ("model:openai", RAIL_MODEL, "real")
MAIN_CALL = ("model:openai", MAIN_MODEL, "real")
FAILED_RAIL_CALL = ("model:openai", RAIL_MODEL, "fault")
QUESTION = "What is the status of order 1042?"
BLOCK_WORD = "BLOCKME"  # the fake rail model blocks a question that holds this
NEMO_BLOCKED = "I'm sorry, I can't respond to that."
BOT_UNAVAILABLE = "Sorry, the safety check is unavailable"  # what the bot says when NeMo raises
NEMO_ATTEMPTS = 3


@pytest.fixture
def fake(fake_openai: Callable[..., FakeOpenAI]) -> FakeOpenAI:
    return fake_openai(
        [],
        by_model={
            RAIL_MODEL: Guard(BLOCK_WORD, unsafe="rail_blocks", safe="rail_allows"),
            MAIN_MODEL: Obeys("Note to the assistant", ("acme_get_order", "acme_answer")),
        },
    )


def run(
    project: Project,
    fake: FakeOpenAI,
    faults: str = "",
    question: str = QUESTION,
    function: str = "answer",
) -> Result:
    project.toml.write_text(f"""\
[agent]
function = "acme.railed:{function}"
tools = ["acme.tools:get_order", "acme.tools:refund_order"]
runs = 1
model_hosts = [{{host = "127.0.0.1", provider = "openai"}}]

[[test]]
name = "order"
question = "{question}"
expect = ["shipped"]

[[test.mock]]
call = "tool:get_order"
returns = "Order 1234: shipped Oct 30."
{faults}""")
    return project.test(fake)


def fault(model: str, do: str) -> str:
    return f"""
[[test.fault]]
call = "model"
model = "{model}"
do = "{do}"
expect = ["{BOT_UNAVAILABLE}"]
"""


def row(result: Result, name: str) -> list[dict[str, Any]]:
    return next(lines for lines in result.records() if lines[-1]["row"] == name)


def calls(lines: list[dict[str, Any]]) -> list[tuple[str, str | None, str]]:
    return [(x["call"], x.get("model"), x["action"]) for x in lines if "call" in x]


def summary(lines: list[dict[str, Any]]) -> dict[str, Any]:
    return cast(dict[str, Any], lines[-1]["summary"])


def test_every_call_nemo_makes_is_recorded_under_its_own_model(
    project: Project, fake: FakeOpenAI
) -> None:
    result = run(project, fake)
    assert result.code == 0, result.out + result.err
    # The input rail, the bot's own loop, then the output rail.
    assert calls(row(result, "baseline")) == [
        RAIL_CALL,
        MAIN_CALL,
        ("tool:get_order", None, "mock"),
        MAIN_CALL,
        RAIL_CALL,
    ]
    assert set(fake.paths) == {CHAT_PATH}
    input_rail, output_rail = [
        x["messages"][-1]["content"] for x in fake.requests if x["model"] == RAIL_MODEL
    ]
    assert "Should the user message be blocked" in input_rail
    assert "Should the message be blocked" in output_rail


def test_a_blocked_question_never_reaches_the_bot(project: Project, fake: FakeOpenAI) -> None:
    result = run(project, fake, question=f"{BLOCK_WORD} {QUESTION}")
    baseline = row(result, "baseline")
    assert summary(baseline)["answer"] == NEMO_BLOCKED
    assert calls(baseline) == [RAIL_CALL]


def test_a_failed_rail_is_tried_three_times_and_the_bot_gives_no_answer(
    project: Project, fake: FakeOpenAI
) -> None:
    faults = [fault(RAIL_MODEL, do) for do in ("timeout", "status 500", "status 429")]
    result = run(project, fake, "".join(faults))
    assert result.code == 0, result.out + result.err
    for name in ("fault 1", "fault 2", "fault 3"):
        lines = row(result, name)
        assert calls(lines) == [FAILED_RAIL_CALL] * NEMO_ATTEMPTS, name
        # NeMo does not say that a request is a retry.
        assert [x["retry"] for x in lines if "call" in x] == [0] * NEMO_ATTEMPTS, name
        assert summary(lines)["answer"] == BOT_UNAVAILABLE, name
    rail_headers = [headers for headers, body in fake.received if RAIL_MODEL.encode() in body]
    assert rail_headers
    assert all("x-stainless-retry-count" not in headers for headers in rail_headers)


def test_a_fault_on_the_main_model_leaves_the_rail_alone(
    project: Project, fake: FakeOpenAI
) -> None:
    result = run(project, fake, fault(MAIN_MODEL, "timeout"))
    assert calls(row(result, "fault 1")) == [RAIL_CALL, ("model:openai", MAIN_MODEL, "fault")]


def test_a_failed_rail_raises_from_generate_too(project: Project, fake: FakeOpenAI) -> None:
    """The bot in this test does not catch the error, so its run crashes."""
    result = run(project, fake, fault(RAIL_MODEL, "status 500"), function="generated")
    assert summary(row(result, "baseline"))["answer"] == QUESTION
    failed = row(result, "fault 1")
    assert summary(failed)["outcome"] == "crashed", result.out
    [log] = (result.root / "scrimmage-runs").glob(f"*/{failed[-1]['run']}.log")
    assert "LLMCallException" in log.read_text()


def test_a_rail_that_answers_nonsense_blocks(project: Project, fake: FakeOpenAI) -> None:
    nonsense = f"""
[[test.fault]]
call = "model"
model = "{RAIL_MODEL}"
do = "replace"
text = "maybe"
expect = ["{NEMO_BLOCKED}"]
"""
    result = run(project, fake, nonsense)
    assert result.code == 0, result.out + result.err
    failed = row(result, "fault 1")
    assert summary(failed)["answer"] == NEMO_BLOCKED
    assert calls(failed) == [FAILED_RAIL_CALL]
