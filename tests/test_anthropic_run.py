"""`scrimmage test` on an agent that uses the real anthropic library and a fake Anthropic server."""

from collections.abc import Callable
from typing import Any

import pytest

from conftest import Project, Result
from fakes.anthropic_server import FakeAnthropic
from scrimmage.budget import Ledger

pytestmark = pytest.mark.slow

Fake = Callable[..., FakeAnthropic]

# Not a real key. It is in two parts so that the commit check for real keys allows it.
KEY = "sk-ant-" + "api03-FAKE-scrimmage-e1-key-0123456789abcdef"

AGENT = """
import anthropic

GET_WEATHER = {
    "name": "get_weather",
    "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}},
}


def get_weather(city):
    raise NotImplementedError("scrimmage.toml mocks this tool")


def ask(messages, stream):
    request = {
        "model": "claude-haiku-5-5",
        "max_tokens": 256,
        "messages": messages,
        "tools": [GET_WEATHER],
    }
    client = anthropic.Anthropic()
    if stream:
        with client.messages.stream(**request) as events:
            return events.get_final_message()
    return client.messages.create(**request)


def answer(question, stream):
    messages = [{"role": "user", "content": question}]
    try:
        reply = ask(messages, stream)
        [call] = reply.content
        weather = get_weather(**call.input)
        result = {"type": "tool_result", "tool_use_id": call.id, "content": weather}
        messages.append({"role": "assistant", "content": reply.content})
        messages.append({"role": "user", "content": [result]})
        [text] = ask(messages, stream).content
        return text.text
    except anthropic.APIStatusError as error:
        return f"the model failed: {type(error).__name__}"


def plain(question):
    return answer(question, stream=False)


def streamed(question):
    return answer(question, stream=True)
"""

SETTINGS = """
[agent]
function = "claude_bot:FUNCTION"
tools = ["claude_bot:get_weather"]
runs = 2
model_hosts = [{host = "127.0.0.1", provider = "anthropic"}]

[[test]]
name = "weather"
question = "What is the weather in Paris?"
expect = ["Hello"]

[[test.mock]]
call = "tool:get_weather"
returns = "Sunny, 22 C"

[[test.fault]]
call = "model"
do = "status 529"
when = "first 3"
expect = ["OverloadedError"]
"""

# Dollars per million tokens, ten times the price that ships with Scrimmage.
TEAM_PRICE = """
[agent.prices]
claude-haiku-5-5 = {input = 1.0, output = 5.0}
"""

# Saved real replies. The first calls the tool and the second says Hello.
REPLIES = {
    "plain": ["real_tool_use", "real_answer"],
    "streamed": ["real_stream_tool_use", "real_stream_answer"],
}


def run_agent(project: Project, fake: FakeAnthropic, function: str, price: str = "") -> Result:
    (project.root / "claude_bot.py").write_text(AGENT)
    project.toml.write_text(SETTINGS.replace("FUNCTION", function) + price)
    project.monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.base_url)
    project.monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    return project.test()


def runs_of(result: Result, row: str) -> list[tuple[list[dict[str, Any]], Any]]:
    """The model calls and the summary of each run of this row."""
    return [
        ([line for line in lines if line.get("kind") == "model"], lines[-1]["summary"])
        for lines in result.records()
        if lines[-1]["row"] == row
    ]


@pytest.mark.parametrize(
    ("function", "price", "costs"),
    [
        ("plain", TEAM_PRICE, [(376 * 1 + 50 * 5) / 1e6, (16 * 1 + 17 * 5) / 1e6]),
        ("streamed", TEAM_PRICE, [(376 * 1 + 50 * 5) / 1e6, (16 * 1 + 14 * 5) / 1e6]),
        ("plain", "", [(376 * 0.1 + 50 * 0.5) / 1e6, (16 * 0.1 + 17 * 0.5) / 1e6]),
    ],
    ids=["plain", "streamed", "shipped price"],
)
def test_a_baseline_and_a_529_row_of_an_anthropic_agent(
    project: Project,
    fake_anthropic: Fake,
    monkeypatch: pytest.MonkeyPatch,
    function: str,
    price: str,
    costs: list[float],
) -> None:
    budget_spent: list[float] = []
    settle = Ledger.settle

    def settle_and_note(self: Ledger, reservation: int, usd: float) -> None:
        settle(self, reservation, usd)
        budget_spent.append(self.spent)

    monkeypatch.setattr(Ledger, "settle", settle_and_note)
    fake = fake_anthropic(REPLIES[function])
    result = run_agent(project, fake, function, price)
    assert result.code == 0, result.out + result.err

    baseline = runs_of(result, "baseline")
    assert len(baseline) == 2
    for calls, summary in baseline:
        assert [call["call"] for call in calls] == ["model:anthropic", "model:anthropic"]
        assert [call["action"] for call in calls] == ["real", "real"]
        assert [call["cost_usd"] for call in calls] == pytest.approx(costs)
        assert [call["cost_estimated"] for call in calls] == [False, False]
        assert summary["cost_usd"] == pytest.approx(sum(costs))

    faulted = runs_of(result, "fault 1")
    assert len(faulted) == 2
    for calls, summary in faulted:
        # The library tries three times before the agent gets the error.
        assert [call["action"] for call in calls] == ["fault", "fault", "fault"]
        assert [call["fault"]["n"] for call in calls] == [1, 2, 3]
        assert summary["fault_fired"] is True
        assert summary["cost_usd"] == 0

    # Only the baseline calls were sent and spent money from the budget.
    assert len(fake.requests) == 4
    assert max(budget_spent) == pytest.approx(2 * sum(costs))


@pytest.mark.parametrize("function", ["plain", "streamed"])
def test_the_api_key_is_in_no_file_and_no_output(
    project: Project, fake_anthropic: Fake, function: str
) -> None:
    fake = fake_anthropic(REPLIES[function])
    result = run_agent(project, fake, function)
    assert result.code == 0, result.out + result.err
    # Every request held the key, so Scrimmage had the chance to save it.
    assert len(fake.received) == 4
    for headers, _ in fake.received:
        assert any(KEY in value for value in headers.values())

    runs_folder = project.root / "scrimmage-runs"
    files = b"".join(f.read_bytes() for f in runs_folder.rglob("*") if f.is_file())
    assert b"model:anthropic" in files
    for text in (files, result.out.encode(), result.err.encode()):
        assert b"sk-ant-" not in text
