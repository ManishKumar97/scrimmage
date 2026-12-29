"""Tests of scrimmage init on agents that use the anthropic library, alone or with openai."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from fakes.anthropic_server import FakeAnthropic
from fakes.openai_server import FakeOpenAI
from scrimmage import cli
from scrimmage import init as drafting
from scrimmage.outcomes import OK
from scrimmage.providers.registry import built_in
from test_init import ONE_TEST, REPORT_SCHEMA, agent_table, run, write


@pytest.mark.parametrize(
    ("package", "client", "library"),
    [
        ("anthropic", "Anthropic", "anthropic"),
        ("anthropic", "AsyncAnthropic", "anthropic"),
        ("langchain_anthropic", "ChatAnthropic", "langchain"),
    ],
)
def test_the_reason_for_the_entry_point_names_the_library(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], package: str, client: str, library: str
) -> None:
    code = f"""
        import {package}

        client = {package}.{client}()

        def answer(question):
            return question
        """
    write(tmp_path, {"bot.py": code})
    _, report = run(capsys, str(tmp_path))
    [candidate] = report["entry"]["candidates"]
    assert candidate["why"] == (
        f"one argument, named question, in a module that imports {library} "
        "and builds a model client"
    )
    assert report["model_hosts"] == []


def test_each_client_drafts_its_host_with_its_own_provider(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        import anthropic
        import langchain_anthropic
        import openai

        # Both libraries use one gateway.
        anthropic.Anthropic(base_url="https://gateway.acme.internal:8443/v1")
        openai.OpenAI(base_url="https://gateway.acme.internal:8443/v1")

        anthropic.AsyncAnthropic(base_url="https://async.acme.internal")

        # Only the anthropic library needs no line for Anthropic's own host.
        anthropic.Anthropic(base_url="https://api.anthropic.com")
        openai.OpenAI(base_url="https://api.anthropic.com/v1")

        # The host of a LangChain client is not read.
        langchain_anthropic.ChatAnthropic(base_url="https://langchain.acme.internal")

        def answer(question):
            return question
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path))
    assert exit_code == OK
    jsonschema.validate(report, REPORT_SCHEMA)
    [candidate] = report["entry"]["candidates"]
    assert "in a module that imports openai and anthropic" in candidate["why"]

    hosts = [
        {"host": "api.anthropic.com", "provider": "openai"},
        {"host": "async.acme.internal", "provider": "anthropic"},
        {"host": "gateway.acme.internal", "provider": "anthropic"},
        {"host": "gateway.acme.internal", "provider": "openai"},
    ]
    assert report["model_hosts"] == [{**host, "found_by": "static"} for host in hosts]
    settings = tmp_path / "scrimmage.toml"
    assert agent_table(settings)["model_hosts"] == hosts
    settings.write_text(settings.read_text() + ONE_TEST)
    assert cli.main(["check", str(settings)]) == OK


def test_init_knows_the_library_and_the_clients_of_every_provider() -> None:
    providers = {provider.name for provider in built_in().providers}
    assert set(drafting.MODEL_LIBRARIES) == providers
    assert set(drafting.CLIENTS.values()) == providers
    assert providers <= set(drafting.LIBRARIES)


@pytest.mark.parametrize(
    ("provider", "output_limit", "drafted"),
    [
        ("anthropic", 16384, {}),
        ("anthropic", 16385, {"hold_output_tokens": 16384}),
        ("openai", 16384, {"model_hosts": [{"host": "api.anthropic.com", "provider": "openai"}]}),
    ],
    ids=["nothing to add", "large output limit", "host of another provider"],
)
def test_the_draft_adds_only_the_settings_that_the_probed_request_needs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    output_limit: int,
    drafted: dict[str, Any],
) -> None:
    request = {
        "host": "api.anthropic.com",
        "method": "POST",
        "path": "/v1/messages",
        "provider": provider,
    }
    notice: dict[str, object] = {
        "tools": [],
        "model_request": request,
        "output_hold_tokens": output_limit,
    }
    result = drafting.Probe(ran=True, outcome="stopped", notice=notice)
    monkeypatch.setattr(drafting, "run_probe", lambda *args: result)
    write(tmp_path, {"bot.py": "def answer(question):\n    return question\n"})
    run(capsys, str(tmp_path), "--probe", "bot:answer")
    settings = agent_table(tmp_path / "scrimmage.toml")
    assert settings == {"function": "bot:answer", "real": [], **drafted}


@pytest.mark.slow
def test_the_probe_reads_an_anthropic_request_and_sends_nothing(
    tmp_path: Path,
    fake_anthropic: Callable[..., FakeAnthropic],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code = """
        import anthropic

        client = anthropic.Anthropic(max_retries=0)

        def get_order(): ...

        def ask(**options):
            client.messages.create(model="claude-sonnet-4-6", messages=[], timeout=60, **options)

        def answer(question):
            ask(max_tokens=16)
            tool = {"name": "get_order", "input_schema": {"type": "object"}}
            ask(max_tokens=128000, tools=[tool])
        """
    write(tmp_path, {"bot.py": code})
    server = fake_anthropic([])
    monkeypatch.setenv("ANTHROPIC_BASE_URL", server.base_url)
    # The probe must work without a key.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert server.received == []
    jsonschema.validate(report, REPORT_SCHEMA)
    assert report["probe"]["outcome"] == (
        "stopped at POST /v1/messages on 127.0.0.1, refused before it was sent; "
        "passed 1 request with no tools, such as guardrails"
    )
    host = {"host": "127.0.0.1", "provider": "anthropic"}
    assert report["model_hosts"] == [{**host, "found_by": "probe"}]

    settings = tmp_path / "scrimmage.toml"
    assert agent_table(settings) == {
        "function": "bot:answer",
        "tools": ["bot:get_order"],
        "model_hosts": [host],
        "hold_output_tokens": 16384,
        "real": [],
    }
    text = settings.read_text()
    assert "# The probe saw a request for up to 128000 output tokens" in text
    assert "a longer reply can pass max_cost_usd" in text
    settings.write_text(text + ONE_TEST)
    assert cli.main(["check", str(settings)]) == OK


@pytest.mark.slow
def test_the_probe_sets_no_placeholder_key_when_the_agent_has_a_key(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A placeholder key for Anthropic would make this agent choose the wrong client."""
    code = """
        import os
        import anthropic
        import openai

        def answer(question):
            messages = [{"role": "user", "content": question}]
            if os.environ.get("ANTHROPIC_API_KEY"):
                client = anthropic.Anthropic(max_retries=0)
                client.messages.create(model="m", max_tokens=16, messages=messages)
            else:
                client = openai.OpenAI(max_retries=0)
                client.chat.completions.create(model="m", messages=messages)
            return "done"
        """
    write(tmp_path, {"bot.py": code})
    server = fake_openai([])
    monkeypatch.setenv("OPENAI_BASE_URL", server.base_url)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert server.received == []
    assert "ended by itself; passed 1 request with no tools" in report["probe"]["outcome"]
    host = {"host": "127.0.0.1", "provider": "openai"}
    assert report["model_hosts"] == [{**host, "found_by": "probe"}]
    settings = agent_table(tmp_path / "scrimmage.toml")
    assert settings == {"function": "bot:answer", "model_hosts": [host], "real": []}
