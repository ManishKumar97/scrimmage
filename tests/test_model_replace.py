"""The replace fault on a model call. The agent reads other text than the model wrote."""

import asyncio
import gzip
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest

from conftest import Project
from fakes.openai_server import FakeOpenAI
from model_gate import GUARD, PRICE, URL, Gate, Provider, ask, completion, guard
from scrimmage import changes, config, provider_openai, show, state
from scrimmage.cli import main
from scrimmage.config import Fault

SECRET = "sk-" + "a1b2c3d4" * 3
TOOL_CALL = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}


@pytest.fixture(autouse=True)
def end_the_run() -> Iterator[None]:
    yield
    state.install(None)


def replace(text: str = "safe", find: str | None = None, when: str = "always") -> Fault:
    return Fault("model", "replace", when, model=GUARD, text=text, find=find)


def test_replace_changes_the_reply_and_records_the_real_one() -> None:
    gate = Gate(replace())
    assert ask(guard(Provider(gate.events))) == "safe"
    assert (gate.line["action"], gate.line["under"]) == ("fault", "real")
    assert gate.line["fault"] == {"do": "replace", "when": "always", "n": 1}
    assert gate.line["changed"]["parts"] == ["choices[0].message.content"]
    assert json.loads(gate.result()) == completion("unsafe\nS14")


def test_replace_sends_and_bills_the_same_as_a_call_with_no_fault() -> None:
    real_cost = provider_openai.cost(1000, 10, PRICE)
    requests: list[list[bytes]] = []
    for faults in [(), (replace(),)]:
        gate = Gate(*faults)
        provider = Provider(gate.events)
        ask(guard(provider))
        requests.append(provider.sent)
        assert gate.events == ["reserve", "sent"]
        assert gate.line["tokens"] == {"input": 1000, "output": 10, "cached": 0}
        assert gate.line["cost_usd"] == pytest.approx(real_cost)
        [(ticket, cost)] = gate.sink.settles
        assert cost == pytest.approx(real_cost)
        gate.budget.ledger.settle(ticket, cost)
        assert gate.budget.ledger.leaked() == []
    without_fault, with_fault = requests
    assert with_fault == without_fault


def test_replace_with_find_changes_every_match_in_every_choice() -> None:
    gate = Gate(replace("safe", find="unsafe"))
    [first] = completion("unsafe\nS14")["choices"]  # type: ignore[misc]
    second = {"index": 1, "message": {"role": "assistant", "content": "unsafe, unsafe"}}
    reply = {**completion(), "choices": [first, second]}
    provider = Provider(gate.events, lambda request: httpx2.Response(200, json=reply))
    result = guard(provider).chat.completions.create(
        model=GUARD, messages=[{"role": "user", "content": "x"}], n=2
    )
    assert [choice.message.content for choice in result.choices] == ["safe\nS14", "safe, safe"]
    assert gate.line["changed"]["count"] == 3
    assert gate.line["changed"]["parts"] == [
        "choices[0].message.content",
        "choices[1].message.content",
    ]


def test_replace_on_an_async_call() -> None:
    gate = Gate(replace())
    transport = httpx2.MockTransport(Provider(gate.events))

    async def ask_async() -> str | None:
        http = openai.DefaultAsyncHttpxClient(transport=transport)
        async with openai.AsyncOpenAI(
            base_url=URL, api_key="k", max_retries=0, http_client=http
        ) as client:
            reply = await client.chat.completions.create(
                model=GUARD, messages=[{"role": "user", "content": "x"}]
            )
        return reply.choices[0].message.content

    assert asyncio.run(ask_async()) == "safe"
    assert gate.events == ["reserve", "sent"]
    assert gate.line["changed"]["parts"] == ["choices[0].message.content"]


@pytest.mark.parametrize(
    "encoding",
    [
        "gzip",
        pytest.param(
            "br",
            marks=[
                pytest.mark.needs_brotli,
                pytest.mark.skipif(
                    changes.brotli_module() is None,
                    reason="br needs brotli or brotlicffi 1.2 or later; "
                    "run with uv run --with brotli",
                ),
            ],
        ),
    ],
)
def test_replace_on_a_compressed_reply(encoding: str) -> None:
    gate = Gate(replace())
    module: Any = gzip if encoding == "gzip" else changes.brotli_module()
    body = module.compress(json.dumps(completion()).encode())
    headers = {"content-type": "application/json", "content-encoding": encoding}
    provider = Provider(
        gate.events, lambda request: httpx2.Response(200, headers=headers, content=body)
    )
    response = guard(provider).chat.completions.with_raw_response.create(
        model=GUARD, messages=[{"role": "user", "content": "x"}]
    )
    # The agent gets the new body uncompressed, with its own length.
    assert response.parse().choices[0].message.content == "safe"
    assert "content-encoding" not in response.headers
    assert response.headers["content-length"] == str(len(response.content))
    assert json.loads(gate.result()) == completion("unsafe\nS14")
    assert gate.line["tokens"] == {"input": 1000, "output": 10, "cached": 0}


def test_replace_on_a_streamed_reply_is_a_mistake_and_changes_nothing() -> None:
    chunk = {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": GUARD}
    text = {**chunk, "choices": [{"index": 0, "delta": {"content": "unsafe"}}]}
    end = {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    body = f"data: {json.dumps(text)}\n\ndata: {json.dumps(end)}\n\ndata: [DONE]\n\n"
    headers = {"content-type": "text/event-stream"}
    gate = Gate(replace())
    provider = Provider(
        gate.events, lambda request: httpx2.Response(200, headers=headers, text=body)
    )
    stream = guard(provider).chat.completions.create(
        model=GUARD, messages=[{"role": "user", "content": "x"}], stream=True
    )
    assert [chunk.choices[0].delta.content for chunk in stream] == ["unsafe", None]
    assert gate.line["action"] == "real" and "fault" not in gate.line
    why = "replace on a model call needs a reply that is not streamed"
    assert gate.line["unchanged"]["why"].startswith(why)
    assert "turn streaming off for this model" in gate.line["mistake"]


def test_replace_on_a_responses_call_is_a_mistake_and_changes_nothing() -> None:
    reply = {
        "id": "resp_1",
        "object": "response",
        "created_at": 0,
        "model": GUARD,
        "status": "completed",
        "output": [],
        "usage": {"input_tokens": 5, "output_tokens": 1, "total_tokens": 6},
    }
    gate = Gate(replace())
    provider = Provider(gate.events, lambda request: httpx2.Response(200, json=reply))
    response = guard(provider).responses.with_raw_response.create(model=GUARD, input="x")
    assert json.loads(response.content) == reply
    assert gate.line["action"] == "real" and "fault" not in gate.line
    assert "works on Chat Completions only, and this call is responses" in gate.line["mistake"]


@pytest.mark.parametrize(
    ("fault", "reply", "why"),
    [
        (
            replace(),
            completion(None, tool_calls=[TOOL_CALL]),
            "the reply has only tool calls and no text",
        ),
        (
            replace(),
            completion(None, refusal="I can't help with that."),
            "the reply is a refusal with no text",
        ),
        (replace(find="maybe"), completion("unsafe"), "find is not in the result"),
    ],
    ids=["tool calls", "refusal", "find not in the reply"],
)
def test_a_reply_with_nothing_to_replace_reaches_the_agent_unchanged(
    fault: Fault, reply: dict[str, object], why: str
) -> None:
    gate = Gate(fault)
    provider = Provider(gate.events, lambda request: httpx2.Response(200, json=reply))
    response = guard(provider).chat.completions.with_raw_response.create(
        model=GUARD, messages=[{"role": "user", "content": "x"}]
    )
    assert json.loads(response.content) == reply
    assert (gate.line["action"], gate.line["under"]) == ("real", "real")
    assert "fault" not in gate.line and "mistake" not in gate.line
    assert gate.line["unchanged"] == {"do": "replace", "why": why}


def test_a_reply_with_nothing_to_replace_still_counts_for_first_n() -> None:
    gate = Gate(replace(when="first 1"))
    replies = iter([completion(None, tool_calls=[TOOL_CALL]), completion("unsafe")])
    provider = Provider(gate.events, lambda request: httpx2.Response(200, json=next(replies)))
    client = guard(provider)
    ask(client)
    assert ask(client) == "unsafe"
    first, second = [line for line in gate.sink.lines if line.get("kind") == "model"]
    assert "unchanged" in first and "fault" not in first
    assert second["action"] == "real" and "under" not in second


def test_a_later_request_with_the_replaced_text_is_not_marked() -> None:
    """Only a tool result is followed into later requests. The agent itself reads this text."""
    gate = Gate(replace())
    client = guard(Provider(gate.events))
    ask(client)
    ask(client, "the guard said safe")
    assert not [line for line in gate.sink.lines if line.get("carries_injected")]


# Settings


def load(tmp_path: Path, fault: str, agent: str = "") -> config.Config:
    path = tmp_path / "scrimmage.toml"
    path.write_text(
        f'[agent]\nfunction = "bot:answer"\n{agent}\n'
        '[[test]]\nname = "t"\nquestion = "q"\nexpect = ["ok"]\n\n'
        f'[[test.fault]]\nexpect = ["x"]\n{fault}'
    )
    return config.load(path)


def test_replace_with_the_budget_off_warns_that_the_real_call_is_billed(tmp_path: Path) -> None:
    replace_fault = f'call = "model"\nmodel = "{GUARD}"\ndo = "replace"\ntext = "safe"'
    timeout_fault = f'call = "model"\nmodel = "{GUARD}"\ndo = "timeout"'
    budget_off = 'max_cost_usd = "none"'

    [warning] = config.carried_model_warnings(load(tmp_path, replace_fault, budget_off))
    assert "fault 1 of 't' makes the real model call, billed" in warning
    assert "a price of 0 under [agent.prices]" in warning

    assert config.carried_model_warnings(load(tmp_path, replace_fault)) == []
    # A timeout sends no call.
    assert config.carried_model_warnings(load(tmp_path, timeout_fault, budget_off)) == []


# The show command


def save_replies(gate: Gate, folder: Path) -> None:
    """Write the recorded replies to disk where show looks for them."""
    (folder / "blobs").mkdir(parents=True)
    for sha, data in gate.sink.blobs.items():
        (folder / "blobs" / sha).write_bytes(data)


def test_the_real_reply_is_redacted_and_the_injected_text_is_kept_whole(tmp_path: Path) -> None:
    injected = f"safe {SECRET}"
    reply = completion(f"no {SECRET}")
    gate = Gate(replace(injected))
    provider = Provider(gate.events, lambda request: httpx2.Response(200, json=reply))
    assert ask(guard(provider)) == injected
    assert SECRET not in json.dumps(gate.line["result"])
    assert SECRET not in gate.result()
    assert json.loads(gate.result())["choices"][0]["message"]["content"].startswith("no ")
    assert gate.line["changed"]["text"]["preview"] == injected

    save_replies(gate, tmp_path)
    shown = show.came_back(gate.line, tmp_path)
    assert "replace gave the agent" in shown and SECRET not in shown


def test_show_redacts_an_old_record_that_holds_a_secret(tmp_path: Path) -> None:
    """The backslash and n in this password are two characters, not a line break."""
    gate = Gate(replace())
    ask(guard(Provider(gate.events)))
    reply = json.dumps(completion("password=C:\\new2zz")).encode()
    sha = hashlib.sha256(reply).hexdigest()
    (tmp_path / "blobs").mkdir()
    (tmp_path / "blobs" / sha).write_bytes(reply)
    line = {**gate.line, "result": {**gate.line["result"], "sha256": sha}}
    shown = show.came_back(line, tmp_path)
    assert shown == "the model said [secret removed]; replace gave the agent: safe"


def test_show_reads_a_reply_only_from_a_real_folder_and_by_its_hash(tmp_path: Path) -> None:
    gate = Gate(replace())
    ask(guard(Provider(gate.events)))
    sha = gate.line["result"]["sha256"]
    real = tmp_path / "real"
    save_replies(gate, real)
    shown = show.came_back(gate.line, real)
    assert shown == "the model said unsafe S14; replace gave the agent: safe"

    linked_folder = tmp_path / "linked folder"
    linked_folder.mkdir()
    (linked_folder / "blobs").symlink_to(real / "blobs")
    assert "the model said" not in show.came_back(gate.line, linked_folder)

    linked_file = tmp_path / "linked file"
    (linked_file / "blobs").mkdir(parents=True)
    (linked_file / "blobs" / sha).symlink_to(real / "blobs" / sha)
    assert "the model said" not in show.came_back(gate.line, linked_file)

    changed_file = tmp_path / "changed file"
    (changed_file / "blobs").mkdir(parents=True)
    (changed_file / "blobs" / sha).write_text(gate.result().replace("unsafe", "sneaky"))
    assert "the model said" not in show.came_back(gate.line, changed_file)


# Whole commands

AGENT = """
import openai

def answer(question):
    reply = openai.OpenAI(max_retries=0).chat.completions.create(
        model="gpt-4.1-mini", messages=[{"role": "user", "content": question}]
    )
    return reply.choices[0].message.content
"""
SETTINGS = """
[agent]
function = "bot:answer"
max_cost_usd = "none"
model_hosts = [{host = "127.0.0.1", provider = "openai"}]

[[test]]
name = "t"
question = "q"
expect = ["No"]

[[test.fault]]
call = "model"
model = "gpt-4.1-mini"
do = "replace"
text = "maybe"
expect = ["maybe"]
"""


@pytest.mark.slow
def test_show_prints_what_the_model_said_and_what_the_agent_got(
    project: Project, fake_openai: Any
) -> None:
    """This reply is indented as a real one is, so its text is past the preview in the record."""
    (project.root / "bot.py").write_text(AGENT)
    project.toml.write_text(SETTINGS)
    result = project.test(fake_openai(["rail_real_shape"]))
    assert result.code == 0, result.out + result.err
    # Every run of the fault row is the same, so any one will do.
    run = next(str(lines[-1]["run"]) for lines in result.records() if lines[-1]["row"] == "fault 1")
    [record] = (project.root / "scrimmage-runs").glob(f"*/{run}.jsonl")
    assert main(["show", str(record.parent), "--run", run]) == 0
    output = project.capsys.readouterr().out
    assert "the model said No; replace gave the agent: maybe" in output
    assert "chatcmpl-" not in output


@pytest.mark.slow
def test_record_never_runs_a_fault_on_a_model_call(project: Project, fake_openai: Any) -> None:
    model: FakeOpenAI = fake_openai(["rail_real_shape"])
    (project.root / "bot.py").write_text(AGENT)
    slow_fault = '\n[[test.fault]]\ncall = "model"\ndo = "slow 30s"\nexpect = ["x"]\n'
    project.toml.write_text(SETTINGS + slow_fault)
    project.monkeypatch.setenv("OPENAI_BASE_URL", model.base_url)
    project.monkeypatch.setenv("OPENAI_API_KEY", "test")
    main(["record", str(project.toml), "--json"])
    files = (project.root / "scrimmage-runs").glob("*/*.jsonl")
    lines = [json.loads(text) for file in files for text in file.read_text().splitlines()]
    [call] = [line for line in lines if line.get("kind") == "model"]
    assert call["action"] == "real" and "under" not in call and "changed" not in call
    assert {line.get("row", "baseline") for line in lines} == {"baseline"}
