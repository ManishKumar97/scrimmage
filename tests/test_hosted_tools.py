"""Tests of the tools a model request offers. A request that offers an unsafe tool is not sent."""

import json
from collections.abc import Callable

import pytest

from conftest import EXAMPLE_FAULT, Project
from fakes.openai_server import FakeOpenAI
from scrimmage import provider_openai
from scrimmage.providers.base import Offered
from scrimmage.providers.impl.wire import wrap_fields

Fake = Callable[..., FakeOpenAI]


def use_agent(project: Project, function: str) -> None:
    project.edit(
        'function = "acme.agent:answer"', f'function = "{function}"\nruns = 1\nparallel = 1'
    )


def rename_get_order(project: Project) -> None:
    """The model sees the tool get_order as lookup-order."""
    project.edit('"acme.tools:get_order"', '{path = "acme.tools:get_order", name = "lookup-order"}')
    project.edit('"tool:get_order"', '"tool:lookup-order"')


# Whole test runs


@pytest.mark.slow
def test_an_unlisted_hosted_mcp_server_is_never_sent(project: Project, fake_openai: Fake) -> None:
    use_agent(project, "acme.rag:answer_hosted")
    fake = fake_openai([])
    result = project.test(fake)
    assert fake.paths == []
    assert result.code == 2
    assert 'add "hosted:mcp/orders" to [agent] real' in result.out
    refused = next(x for x in result.records()[0] if x.get("action") == "refused")
    assert refused["reason"] == "hosted"
    assert refused["by_config"] is True


@pytest.mark.slow
def test_a_listed_hosted_mcp_server_is_sent(project: Project, fake_openai: Fake) -> None:
    use_agent(project, "acme.rag:answer_hosted")
    project.edit(EXAMPLE_FAULT, "")
    project.edit('["tool:check_inventory"]', '["tool:check_inventory", "hosted:mcp/orders"]')
    fake = fake_openai([], response="response_text")
    result = project.test(fake)
    assert result.finished, result.out
    assert fake.paths == ["/v1/responses"]


@pytest.mark.slow
def test_an_unknown_tool_type_stops_the_test_naming_it(project: Project, fake_openai: Fake) -> None:
    use_agent(project, "acme.rag:answer_odd_tool")
    fake = fake_openai([])
    result = project.test(fake)
    assert fake.paths == []
    assert result.code == 2
    assert "a tool of type teleport" in result.out


@pytest.mark.parametrize("function", ["answer_unseen", "answer_old_functions"])
@pytest.mark.slow
def test_a_tool_no_gate_sees_stops_the_test_before_any_model_call(
    project: Project, fake_openai: Fake, function: str
) -> None:
    use_agent(project, f"acme.rag:{function}")
    fake = fake_openai([])
    result = project.test(fake)
    assert fake.paths == []
    assert result.code == 2
    assert "test mistake" in result.out
    assert "the model would be offered lookup_order, which no gate sees" in result.out
    assert '"package.module:function"' in result.out


@pytest.mark.slow
def test_a_renamed_tool_is_known_by_its_new_name(project: Project, fake_openai: Fake) -> None:
    use_agent(project, "acme.rag:answer_renamed")
    rename_get_order(project)
    result = project.test(fake_openai(["chat_answer", "chat_answer"]))
    assert result.finished, result.out
    calls = [x for run in result.records() for x in run if x.get("kind") == "tool"]
    assert {(x["call"], x["action"]) for x in calls} == {
        ("tool:lookup-order", "mock"),
        ("tool:lookup-order", "fault"),
    }


@pytest.mark.slow
def test_a_renamed_tool_is_not_known_by_its_old_name(project: Project, fake_openai: Fake) -> None:
    use_agent(project, "acme.agent:answer")
    rename_get_order(project)
    fake = fake_openai([])
    result = project.test(fake)
    assert fake.paths == []
    assert "the model would be offered get_order, which no gate sees" in result.out


@pytest.mark.slow
def test_a_provider_tool_that_only_reads_is_allowed_with_a_warning(
    project: Project, fake_openai: Fake
) -> None:
    use_agent(project, "acme.rag:answer_web_search")
    project.edit(EXAMPLE_FAULT, "")
    result = project.test(fake_openai(["chat_answer"]))
    assert result.finished, result.out
    model_call = next(x for x in result.records()[0] if x.get("kind") == "model")
    assert model_call["hosted_reads"] == ["web_search"]
    assert "1 model request offered provider tools that only read" in result.out


# How OpenAI's requests are read


def test_the_tools_of_a_responses_request_are_sorted_by_who_runs_them() -> None:
    tools = [
        {"type": "function", "name": "get_order"},
        {"type": "computer", "name": "screen"},
        {"type": "shell"},
        {"type": "local_shell"},
        {"type": "apply_patch"},
        {"type": "computer_use_preview"},
        {"type": "tool_search", "execution": "client", "name": "find_tool"},
        {"type": "namespace", "tools": [{"type": "function", "name": "inner"}]},
        {"type": "web_search"},
        {"type": "code_interpreter"},
        {"type": "tool_search", "execution": "server"},
        {"type": "mcp", "server_label": "orders"},
        {"type": "brand_new"},
        {"name": "no_type"},
    ]
    offered = provider_openai.offered("/v1/responses", wrap_fields({"tools": tools}))
    assert offered == Offered(
        agent=[
            "get_order",
            "screen",
            "shell",
            "local_shell",
            "apply_patch",
            "computer_use_preview",
            "find_tool",
            "inner",
        ],
        hosted_reads=["web_search", "code_interpreter", "tool_search"],
        hosted_writes=["orders"],
        unknown=["brand_new", "(no type)"],
        described=offered.described,
    )


def test_the_tools_of_a_chat_request_are_sorted_by_who_runs_them() -> None:
    request = {
        "tools": [
            {"type": "function", "function": {"name": "get_order"}},
            {"type": "custom", "custom": {"name": "write_query"}},
            {"type": "brand_new"},
        ],
        "functions": [{"name": "old_form"}],
        "web_search_options": {},
    }
    offered = provider_openai.offered("/v1/chat/completions", wrap_fields(request))
    assert offered == Offered(
        agent=["old_form", "get_order", "write_query"],
        hosted_reads=["web_search"],
        unknown=["brand_new"],
        described=offered.described,
    )


@pytest.mark.parametrize(
    ("method", "path", "kind"),
    [
        ("POST", "/v1/chat/completions", "chat"),
        ("POST", "/openai/v1/chat/completions/", "chat"),
        ("POST", "/v1/responses", "chat"),
        ("POST", "/v1/embeddings", "embeddings"),
        ("POST", "/v1/moderations", "moderations"),
        ("POST", "/v1/responses/input_tokens", "input_tokens"),
        ("GET", "/v1/chat/completions", None),
        ("POST", "/v1/fine_tuning/jobs", None),
        ("POST", "/v1/files", None),
    ],
)
def test_model_addresses_match_by_path_and_method(method: str, path: str, kind: str | None) -> None:
    assert provider_openai.op_for(path, method) == kind


@pytest.mark.parametrize(
    ("status", "error_type", "code"),
    [
        (429, "requests", "rate_limit_exceeded"),
        (599, "server_error", None),
        (418, "invalid_request_error", None),
    ],
)
def test_an_injected_error_has_the_type_and_code_openai_sends(
    status: int, error_type: str, code: str | None
) -> None:
    error = json.loads(provider_openai.error_body(status))["error"]
    assert (error["type"], error["code"]) == (error_type, code)
