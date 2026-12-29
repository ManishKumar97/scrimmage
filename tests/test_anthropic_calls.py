"""Tests of which requests count as Anthropic model calls, and which tools they may offer."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

import config_cases
from model_gate import Gate, Provider
from scrimmage import config, provider_anthropic, state
from scrimmage.config import ModelHost
from scrimmage.errors import ConfigError, ScrimmageRefused
from scrimmage.prices import Rates
from scrimmage.providers.base import Offered
from scrimmage.providers.impl.wire import wrap_fields

REPLY = (Path(__file__).parent / "fixtures" / "anthropic" / "real_answer.json").read_bytes()
BODY = {"model": "claude-test", "max_tokens": 5, "messages": [{"role": "user", "content": "hi"}]}
ANTHROPIC = "https://api.anthropic.com"
GATEWAY = "https://gateway.test"
GATEWAY_HOST = ModelHost("gateway.test", "anthropic")
ORDER_TOOL = {"name": "get_order", "input_schema": {}}
WEB_SEARCH = {"type": "web_search_20250305", "name": "web_search"}


@pytest.fixture(autouse=True)
def remove_the_gate() -> Iterator[None]:
    yield
    state.install(None)


def start_run(*hosts: ModelHost, real: tuple[str, ...] = ()) -> Gate:
    return Gate(hosts=hosts, prices=(("claude-test", Rates(3.0, 15.0)),), real=real)


def send(
    run: Gate, url: str = f"{ANTHROPIC}/v1/messages", method: str = "POST", **fields: Any
) -> httpx2.Response:
    provider = Provider(run.events, lambda _: httpx2.Response(200, content=REPLY))
    with httpx2.Client(transport=httpx2.MockTransport(provider)) as client:
        return client.request(method, url, json={**BODY, **fields})


# Which requests are model calls.


@pytest.mark.parametrize(
    ("server", "hosts"),
    [
        (ANTHROPIC, ()),
        (GATEWAY, (GATEWAY_HOST,)),
        (GATEWAY, (ModelHost("gateway.test", "openai"), GATEWAY_HOST)),
    ],
    ids=["anthropic", "gateway", "gateway for both providers"],
)
def test_a_message_and_a_token_count_are_model_calls(
    server: str, hosts: tuple[ModelHost, ...]
) -> None:
    run = start_run(*hosts)
    assert send(run, f"{server}/v1/messages").content == REPLY
    assert send(run, f"{server}/v1/messages/count_tokens").status_code == 200
    message, count = run.sink.lines
    assert message["call"] == "model:anthropic"
    assert message["tokens"]["input"] == 16
    assert message["cost_usd"] > 0
    assert count["call"] == "model:anthropic/input_tokens"
    assert count["cost_usd"] == 0
    # Counting tokens is free, so only the message holds money.
    assert run.events == ["reserve", "sent", "sent"]


@pytest.mark.parametrize(
    "url",
    [f"{ANTHROPIC}/v1/messages/batches", f"{GATEWAY}/v1/chat/completions"],
    ids=["another Anthropic path", "an OpenAI path on an Anthropic gateway"],
)
def test_any_other_request_to_a_model_host_is_a_web_request(url: str) -> None:
    run = start_run(GATEWAY_HOST)
    assert send(run, url, "GET").status_code == 200
    with pytest.raises(ScrimmageRefused):
        send(run, url)
    assert run.events == ["sent"]
    read, write = run.sink.lines
    assert read["call"] == write["call"] == f"http:{httpx2.URL(url).host}"
    assert write["reason"] == "web_write"


@pytest.mark.parametrize("path", ["/v1/messages", "/v1/messages/count_tokens"])
def test_a_model_call_to_an_unlisted_host_is_refused_and_says_how_to_list_it(path: str) -> None:
    run = start_run()
    with pytest.raises(ScrimmageRefused) as error:
        send(run, GATEWAY + path)
    assert 'Add {host = "gateway.test", provider = "anthropic"}' in str(error.value)
    assert run.events == []


def test_real_cannot_list_a_message_as_a_web_request(tmp_path: Path) -> None:
    """Such a call would run outside the budget."""
    settings = tmp_path / "scrimmage.toml"
    settings.write_text(config_cases.agent('real = ["http:gateway.test POST /v1/messages"]\n'))
    with pytest.raises(ConfigError, match="is a model call, and no budget would cover it") as error:
        config.load(settings)
    assert '{host = "gateway.test", provider = "anthropic"}' in str(error.value)


# Which tools a request may offer.


@pytest.mark.parametrize(
    ("tool", "expected"),
    [
        # The agent runs these itself.
        (ORDER_TOOL, Offered(agent=["get_order"])),
        ({"type": "custom", "name": "get_stock"}, Offered(agent=["get_stock"])),
        ({"type": "text_editor_20250728", "name": "edit"}, Offered(agent=["edit"])),
        ({"type": "bash_20250124"}, Offered(agent=["bash"])),
        ({"type": "memory_20250818"}, Offered(agent=["memory"])),
        ({"type": "computer_20250124"}, Offered(agent=["computer"])),
        # Anthropic runs these, and they only read.
        (WEB_SEARCH, Offered(hosted_reads=["web_search"])),
        ({"type": "web_fetch_20250910"}, Offered(hosted_reads=["web_fetch"])),
        ({"type": "tool_search_tool_bm25"}, Offered(hosted_reads=["tool_search_tool_bm25"])),
        # An unknown type is refused, even when it starts like a known one.
        ({"type": "computer_toolset_20260101"}, Offered(unknown=["computer_toolset_20260101"])),
        # A tool that is not an object has no name, so no gate can see it.
        (7, Offered(agent=[""])),
    ],
)
def test_who_runs_each_tool(tool: object, expected: Offered) -> None:
    request = wrap_fields({**BODY, "tools": [tool]})
    assert provider_anthropic.offered("/v1/messages", request) == expected


@pytest.mark.parametrize("tools", [None, "x", {}])
def test_a_request_whose_tools_are_not_a_list_offers_none(tools: object) -> None:
    request = wrap_fields({**BODY, "tools": tools})
    assert provider_anthropic.offered("/v1/messages", request) == Offered()


def test_a_known_tool_and_a_web_search_are_sent() -> None:
    run = start_run()
    run.run.listed.add("get_order")
    send(run, tools=[ORDER_TOOL, WEB_SEARCH])
    assert run.events == ["reserve", "sent"]
    assert run.line["hosted_reads"] == ["web_search"]


@pytest.mark.parametrize(
    ("tool", "reason"),
    [
        ({"name": "get_other", "input_schema": {}}, "unseen_tool"),
        ({"type": "browser_toolset_20260101", "name": "browser"}, "unknown_tool_type"),
    ],
)
def test_a_request_with_an_unknown_tool_is_never_sent(tool: dict[str, Any], reason: str) -> None:
    run = start_run()
    run.run.listed.add("get_order")
    with pytest.raises(ScrimmageRefused, match=tool.get("type", tool["name"])):
        send(run, tools=[ORDER_TOOL, tool])
    assert run.events == []
    assert run.line["reason"] == reason


def test_tools_an_mcp_server_needs_hosted_mcp_under_real() -> None:
    """An MCP server runs at Anthropic and can change data."""
    docs, orders = "hosted:mcp/docs", "hosted:mcp/orders"
    request: dict[str, Any] = {
        "mcp_servers": [{"type": "url", "url": "https://docs.test/mcp", "name": "docs"}],
        "tools": [{"type": "mcp_toolset", "mcp_server_name": "orders"}],
    }
    for listed, missing in ((orders, docs), (docs, orders)):
        run = start_run(real=(listed,))
        with pytest.raises(ScrimmageRefused, match=f'add "{missing}"'):
            send(run, **request)
        assert run.events == []

    run = start_run(real=(docs, orders))
    assert send(run, **request).status_code == 200
