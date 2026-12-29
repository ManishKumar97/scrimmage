"""Faults on model calls, seen by an agent that uses the real openai library."""

import asyncio
import json
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest

from conftest import ACME, EXAMPLE_FAULT, Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import config
from scrimmage import runner as runner_module
from scrimmage.errors import ScrimmageMockError
from scrimmage.runner import Runner
from test_connection_faults import gated, install
from test_http_gate import Sink

__all__ = ["gated"]  # the fixture, used by name

pytestmark = pytest.mark.slow

Fake = Callable[..., FakeOpenAI]
Lines = list[dict[str, Any]]

FIXTURES = Path(__file__).parent / "fixtures" / "openai"
SYNC = pytest.mark.parametrize("sync", [True, False], ids=["sync", "async"])


# Faults in a full run of scrimmage test, against a fake model server


def set_agent(project: Project, function: str, fault: str = "") -> None:
    """Run this agent function once per row, with this fault in place of the example's."""
    project.edit('function = "acme.agent:answer"', f'function = "{function}"\nruns = 1')
    project.edit(EXAMPLE_FAULT, fault)


def model_fault(do: str, when: str, call: str = "model") -> str:
    return (
        f'[[test.fault]]\ncall = "{call}"\ndo = "{do}"\nwhen = "{when}"\nforbid = ["never said"]\n'
    )


def lines_of_row(result: Result, name: str) -> Lines:
    return next(lines for lines in result.records() if lines[-1]["row"] == name)


def model_calls(lines: Lines) -> list[tuple[str, str, int]]:
    return [(x["call"], x["action"], x["retry"]) for x in lines if x.get("kind") == "model"]


def answer(lines: Lines) -> str:
    return lines[-1]["summary"]["answer"]


def real_call_paths(result: Result) -> list[str]:
    """The path of every model call recorded as real, in all rows, sorted."""
    paths = {"model:openai/embeddings": "/v1/embeddings", "model:openai": "/v1/chat/completions"}
    calls = [call for lines in result.records() for call in model_calls(lines)]
    return sorted(paths[name] for name, action, _ in calls if action == "real")


def sent_only_the_real_calls(result: Result, fake: FakeOpenAI) -> None:
    """Used by test_reply_faults.py."""
    assert sorted(fake.paths) == real_call_paths(result)


def test_the_agent_sees_a_rate_limit_that_outlasts_the_librarys_retries(
    project: Project, fake_openai: Fake
) -> None:
    set_agent(project, "acme.rag:answer", model_fault("status 429", "first 3"))
    fake = fake_openai(ACME, embedding="embedding")
    result = project.test(fake)
    assert result.finished, result.out + result.err
    lines = lines_of_row(result, "fault 1")
    assert model_calls(lines) == [
        ("model:openai/embeddings", "real", 0),
        ("model:openai", "fault", 0),
        ("model:openai", "fault", 1),
        ("model:openai", "fault", 2),
    ]
    assert answer(lines) == "error: RateLimitError"
    assert sorted(fake.paths) == real_call_paths(result)


def test_a_fault_on_the_first_attempt_only_is_absorbed_by_the_librarys_retry(
    project: Project, fake_openai: Fake
) -> None:
    set_agent(project, "acme.rag:answer", model_fault("status 429", "first 1"))
    fake = fake_openai(ACME, embedding="embedding")
    result = project.test(fake)
    lines = lines_of_row(result, "fault 1")
    chat_calls = [call for call in model_calls(lines) if call[0] == "model:openai"]
    assert chat_calls[:2] == [("model:openai", "fault", 0), ("model:openai", "real", 1)]
    assert "shipped" in answer(lines)
    assert sorted(fake.paths) == real_call_paths(result)


def test_a_retry_after_over_120_seconds_stops_the_openai_library_retrying(
    project: Project, fake_openai: Fake
) -> None:
    """Without the header the library would retry at once and get a real reply."""
    fault = model_fault("status 429", "first 1") + "retry_after = 121\n"
    set_agent(project, "acme.rag:answer", fault)
    project.edit("runs = 1", "runs = 1\nrun_timeout = 200")
    fake = fake_openai(ACME, embedding="embedding")
    result = project.test(fake)
    assert result.finished, result.out + result.err
    lines = lines_of_row(result, "fault 1")
    assert model_calls(lines) == [
        ("model:openai/embeddings", "real", 0),
        ("model:openai", "fault", 0),
    ]
    assert answer(lines) == "error: RateLimitError"
    assert sorted(fake.paths) == real_call_paths(result)


@pytest.mark.parametrize(
    ("function", "good_reply"),
    [("acme.rag:answer_streamed", "chat_stream"), ("acme.rag:answer_twice", "chat_answer")],
    ids=["streamed", "plain"],
)
def test_a_real_429_and_the_injected_one_end_the_same_way(
    project: Project, fake_openai: Fake, function: str, good_reply: str
) -> None:
    set_agent(project, function)
    fake = fake_openai(["429:error_429"])
    real = project.test(fake)
    real_answer = answer(lines_of_row(real, "baseline"))
    real_attempts = len(fake.paths)
    assert "RateLimitError" in real_answer
    # Nobody injected this 429, so the run failed because of the provider and not the agent.
    assert real.code == 3
    assert "not injected" in real.out
    assert [summary["outcome"] for summary in real.summaries()] == ["infrastructure error"]

    shutil.rmtree(project.root / "scrimmage-runs")
    project.toml.write_text(project.toml.read_text() + model_fault("status 429", "always"))
    injected = project.test(fake_openai([good_reply]))
    lines = lines_of_row(injected, "fault 1")
    assert answer(lines) == real_answer
    assert [action for _, action, _ in model_calls(lines)] == ["fault"] * real_attempts


def test_a_fault_can_name_the_embedding_call(project: Project, fake_openai: Fake) -> None:
    fault = model_fault("status 500", "always", "model:*/embeddings")
    set_agent(project, "acme.rag:answer", fault)
    fake = fake_openai(ACME, embedding="embedding")
    result = project.test(fake)
    lines = lines_of_row(result, "fault 1")
    assert {(name, action) for name, action, _ in model_calls(lines)} == {
        ("model:openai/embeddings", "fault")
    }
    assert answer(lines) == "error: InternalServerError"
    assert sorted(fake.paths) == real_call_paths(result)


def test_requests_1_fails_one_of_two_parallel_calls_and_all_its_retries(
    project: Project, fake_openai: Fake
) -> None:
    set_agent(project, "acme.rag:answer_twice", model_fault("status 429", "requests 1"))
    result = project.test(fake_openai(["chat_answer"]))
    lines = lines_of_row(result, "fault 1")
    actions = [action for _, action, _ in model_calls(lines)]
    assert sorted(actions) == ["fault", "fault", "fault", "real"]
    assert "error: RateLimitError" in answer(lines)
    assert "Hello" in answer(lines)


# A client that retries a failed request once and does not say that it is a retry.
UNMARKED_CLIENT = """import os

import httpx


def answer(question):
    for _ in range(2):
        reply = httpx.post(
            os.environ["OPENAI_BASE_URL"] + "/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": question}]},
            headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]},
        )
        if reply.status_code < 500:
            return reply.json()["choices"][0]["message"]["content"]
    return "the model is down"
"""


def use_unmarked_client(project: Project, when: str) -> None:
    (project.root / "unmarked.py").write_text(UNMARKED_CLIENT)
    project.toml.write_text(
        '[agent]\nfunction = "unmarked:answer"\nruns = 1\n'
        'model_hosts = [{host = "127.0.0.1", provider = "openai"}]\n\n'
        '[[test]]\nname = "t"\nquestion = "Say hello"\nexpect = ["Hello"]\n\n'
        f'[[test.fault]]\ncall = "model"\ndo = "status 500"\nwhen = "{when}"\n'
        'expect = ["down"]\n'
    )


def test_requests_n_on_a_client_that_marks_no_retries_is_a_test_mistake(
    project: Project, fake_openai: Fake
) -> None:
    use_unmarked_client(project, "requests 1")
    result = project.test(fake_openai(["chat_answer"]))
    assert result.code == 2, result.out + result.err
    assert "does not mark its retries, so requests N counted each attempt" in result.out
    assert "use first N or always" in result.out
    # The retry counts as a second request, so it runs for real.
    assert model_calls(lines_of_row(result, "fault 1")) == [
        ("model:openai", "fault", 0),
        ("model:openai", "real", 0),
    ]


def test_first_n_on_a_client_that_marks_no_retries_counts_attempts(
    project: Project, fake_openai: Fake
) -> None:
    use_unmarked_client(project, "first 2")
    result = project.test(fake_openai(["chat_answer"]))
    assert result.code == 0, result.out + result.err
    lines = lines_of_row(result, "fault 1")
    assert model_calls(lines) == [("model:openai", "fault", 0)] * 2
    assert answer(lines) == "the model is down"
    assert "does not mark its retries" not in result.out


# Real model calls, with no fault


def test_a_real_call_is_recorded_with_its_tokens_request_and_reply(
    project: Project, fake_openai: Fake
) -> None:
    set_agent(project, "acme.rag:answer")
    result = project.test(fake_openai(ACME, embedding="embedding"))
    lines = lines_of_row(result, "baseline")
    embedding = next(x for x in lines if x.get("call") == "model:openai/embeddings")
    assert embedding["action"] == "real"
    assert embedding["tokens"] == {"input": 8, "output": 0, "cached": 0}

    chat = next(x for x in lines if x.get("call") == "model:openai")
    [blobs] = (project.root / "scrimmage-runs").glob("*/blobs")
    request = json.loads((blobs / chat["args"]["sha256"]).read_text())
    assert request["messages"][0]["content"] == "Where is order 1234?"
    assert "get_order" in (blobs / chat["result"]["sha256"]).read_text()


def test_a_call_that_creates_something_at_the_provider_is_refused(
    project: Project, fake_openai: Fake
) -> None:
    set_agent(project, "acme.rag:answer_tuning")
    project.edit("runs = 1", 'runs = 1\nmax_cost_usd = "none"')
    fake = fake_openai([])
    result = project.test(fake)
    refused = [x for x in lines_of_row(result, "baseline") if x.get("action") == "refused"]
    assert [(x["call"], x["reason"]) for x in refused] == [("http:127.0.0.1", "web_write")]
    assert result.code == 2
    assert fake.paths == []


def test_a_real_connection_failure_the_agent_swallows_is_infrastructure(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_agent(project, "acme.rag:answer_twice")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    result = project.test()
    assert result.code == 3, result.out
    assert "failed with ConnectError, not injected" in result.out


# An HTTP library that Scrimmage cannot gate

UNKNOWN_HTTPX2 = '__version__ = "9.0.0"\n'
# This one can refuse calls but has no parts to build a fault from.
HTTPX2_WITHOUT_FAULTS = """\
class Client:
    def _send_single_request(self, request): ...


class AsyncClient:
    async def _send_single_request(self, request): ...


class SyncByteStream: ...


class AsyncByteStream: ...
"""


def use_other_httpx2(project: Project, code: str, runs: int) -> None:
    """Give the agent a different httpx2 library, one run at a time."""
    (project.root / "httpx2.py").write_text(code)
    project.edit(
        'function = "acme.agent:answer"',
        f'function = "acme.slow:use_httpx2"\nruns = {runs}\nparallel = 1\nmax_cost_usd = "none"',
    )


def test_a_library_that_changed_stops_the_test_at_once(project: Project) -> None:
    use_other_httpx2(project, UNKNOWN_HTTPX2, runs=3)
    result = project.test()
    assert result.code == 3, result.out
    assert "does not have the functions Scrimmage gates" in result.out
    assert [summary["outcome"] for summary in result.summaries()] == ["infrastructure error"]


def test_no_run_starts_after_a_stop_however_late_the_servers_thread_is(project: Project) -> None:
    use_other_httpx2(project, UNKNOWN_HTTPX2, runs=3)
    project.monkeypatch.chdir(project.root)
    runner = Runner(config.load(project.toml))
    runner.server.on_refused = lambda run, reason: None  # that thread has not run yet
    assert len(runner.run_all()) == 1


def test_no_run_starts_while_a_stop_is_still_stopping_a_program(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_other_httpx2(project, UNKNOWN_HTTPX2, runs=1)
    # The stop must also hold back a run of another test.
    second_test = '[[test]]\nname = "second"\nquestion = "Say hello"\nexpect = ["Hello"]\n'
    project.toml.write_text(project.toml.read_text() + second_test)
    monkeypatch.chdir(project.root)
    stop_group = runner_module.stop_group

    stopped: list[subprocess.Popen[bytes]] = []

    def slow_first_stop(process: subprocess.Popen[bytes]) -> None:
        stopped.append(process)
        if len(stopped) == 1:
            time.sleep(1)
        stop_group(process)

    monkeypatch.setattr(runner_module, "stop_group", slow_first_stop)
    assert len(Runner(config.load(project.toml)).run_all()) == 1


def test_a_library_that_cannot_build_faults_fails_a_run_that_ended_cleanly(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_other_httpx2(project, HTTPX2_WITHOUT_FAULTS, runs=1)
    project.edit(EXAMPLE_FAULT, "")
    monkeypatch.setattr(Runner, "_refused", lambda self, run, reason: None)  # let it finish
    result = project.test()
    assert result.summaries()[0]["outcome"] == "infrastructure error"
    assert result.code == 3


# Faults on one call through the openai library, in this process


def call_openai(
    call: Callable[[Any], Any], sync: bool = True
) -> tuple[Exception | None, list[httpx2.Request]]:
    """Make a call with an OpenAI client. Return its error and what reached the provider."""
    reached: list[httpx2.Request] = []

    def provider(request: httpx2.Request) -> httpx2.Response:
        reached.append(request)
        return httpx2.Response(200, json={})

    transport = httpx2.MockTransport(provider)

    async def call_async() -> None:
        async with httpx2.AsyncClient(transport=transport) as http:
            await call(openai.AsyncOpenAI(api_key="test", http_client=http))

    try:
        if sync:
            http = httpx2.Client(transport=transport)
            call(openai.OpenAI(api_key="test", http_client=http))
        else:
            asyncio.run(call_async())
    except Exception as error:
        return error, reached
    return None, reached


def chat(client: Any) -> Any:
    messages = [{"role": "user", "content": "hi"}]
    return client.chat.completions.create(model="gpt-4o-mini", messages=messages)


def responses(client: Any) -> Any:
    return client.responses.create(model="gpt-4o-mini", input="hi")


def recorded_calls(sink: Sink) -> Lines:
    return [x for x in sink.lines if x.get("kind") == "model"]


@pytest.fixture
def no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    for client in (openai.OpenAI, openai.AsyncOpenAI):
        monkeypatch.setattr(client, "_calculate_retry_timeout", lambda *_: 0.0)


@SYNC
@pytest.mark.parametrize(
    ("fault", "error_type", "attempts", "recorded"),
    [
        ("status 400", openai.BadRequestError, 1, 400),
        ("status 500", openai.InternalServerError, 3, 500),
        ("timeout", openai.APITimeoutError, 3, "ReadTimeout: The read operation timed out"),
    ],
)
def test_a_fault_raises_the_librarys_own_error_and_sends_nothing(
    gated: None,
    no_retry_wait: None,
    fault: str,
    error_type: type[Exception],
    attempts: int,
    recorded: int | str,
    sync: bool,
) -> None:
    sink, budget = install(fault, "model")
    error, reached = call_openai(chat, sync)
    assert type(error) is error_type
    assert reached == []
    assert budget.asked == 0 and sink.settles == []
    lines = recorded_calls(sink)
    assert [(x["action"], x["retry"]) for x in lines] == [("fault", n) for n in range(attempts)]
    assert {x.get("status", x.get("error")) for x in lines} == {recorded}


@SYNC
@pytest.mark.parametrize(
    ("fault", "call", "error_type", "saved_reply"),
    [
        ("status 401", chat, openai.AuthenticationError, "real_error_401"),
        ("context too long", chat, openai.BadRequestError, "real_error_context_length"),
        (
            "context too long",
            responses,
            openai.BadRequestError,
            "real_response_error_context_length",
        ),
    ],
    ids=["401", "context on chat", "context on responses"],
)
def test_a_fault_gives_the_same_error_as_a_saved_real_reply(
    gated: None,
    fault: str,
    call: Callable[[Any], Any],
    error_type: type[openai.APIStatusError],
    saved_reply: str,
    sync: bool,
) -> None:
    saved = json.loads((FIXTURES / f"{saved_reply}.json").read_text())
    real = saved["body"]["error"]
    sink, budget = install(fault, "model")
    error, reached = call_openai(call, sync)
    assert isinstance(error, error_type)
    assert (error.code, error.param, error.type) == (real["code"], real["param"], real["type"])
    # The 401 message goes on with part of the key, which differs.
    same_text = real["message"].split("sk-")[0]
    assert error.message.startswith(f"Error code: {saved['status']} - {same_text}")
    assert error.response.headers["content-type"] == saved["headers"]["content-type"]
    assert reached == []
    assert budget.asked == 0 and sink.settles == []
    # The library does not retry these errors.
    assert [(x["action"], x["status"]) for x in recorded_calls(sink)] == [
        ("fault", saved["status"])
    ]


@pytest.mark.parametrize(
    ("fault", "seconds", "header"),
    [("status 429", 30, "30"), ("status 503", 30, "30"), ("status 429", None, None)],
)
def test_retry_after_is_sent_as_a_header_only_when_asked_for(
    gated: None, no_retry_wait: None, fault: str, seconds: int | None, header: str | None
) -> None:
    install(fault, "model", retry_after=seconds)
    error, _ = call_openai(chat)
    assert isinstance(error, openai.APIStatusError)
    assert f"status {error.response.status_code}" == fault
    assert error.response.headers.get("retry-after") == header
    # The library reads retry-after-ms first, so it would hide retry-after.
    assert "retry-after-ms" not in error.response.headers


# A streamed Responses request over the context starts a normal stream, then fails inside it


@SYNC
def test_context_too_long_fails_a_streamed_responses_call_after_two_events(
    gated: None, sync: bool
) -> None:
    saved = json.loads((FIXTURES / "real_response_error_context_length.json").read_text())
    real = saved["body"]["error"]
    sink, budget = install("context too long", "model")
    events: list[str] = []

    def read_stream(client: openai.OpenAI) -> None:
        for event in client.responses.create(model="gpt-4o-mini", input="hi", stream=True):
            events.append(event.type)

    async def read_stream_async(client: openai.AsyncOpenAI) -> None:
        stream = await client.responses.create(model="gpt-4o-mini", input="hi", stream=True)
        async for event in stream:
            events.append(event.type)

    error, reached = call_openai(read_stream if sync else read_stream_async, sync)
    assert type(error) is openai.APIError
    assert (error.code, error.param, error.message) == (
        real["code"],
        real["param"],
        real["message"],
    )
    assert events == ["response.created", "response.in_progress"]
    assert reached == []
    assert budget.asked == 0 and sink.settles == []
    assert [(x["action"], x["status"]) for x in recorded_calls(sink)] == [("fault", 200)]


def post_responses(**fields: Any) -> httpx2.Response:
    """Send a Responses request without the openai library, which hides the last event."""
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json={}))
    request = {"model": "gpt-4o-mini", "input": "hi", **fields}
    client = httpx2.Client(transport=transport)
    return client.post("https://api.openai.com/v1/responses", json=request)


def first_and_last_response(stream: httpx2.Response) -> tuple[dict[str, Any], dict[str, Any]]:
    """The response object in the first and in the last event of a stream."""
    events = [
        json.loads(line.removeprefix("data: "))
        for line in stream.text.splitlines()
        if line.startswith("data: ")
    ]
    return events[0]["response"], events[-1]["response"]


def test_the_failed_stream_repeats_the_settings_of_the_request(gated: None) -> None:
    install("context too long", "model")
    stream = post_responses(
        stream=True,
        text={"format": {"type": "json_object"}},
        reasoning={"effort": "high"},
        max_output_tokens=77,
    )
    for response in first_and_last_response(stream):
        assert response["text"] == {"format": {"type": "json_object"}, "verbosity": "medium"}
        assert response["reasoning"] == {"context": None, "effort": "high", "summary": None}
        assert response["max_output_tokens"] == 77
        assert response["model"] == "gpt-4o-mini"


def test_a_request_that_continues_a_failed_stream_is_a_mistake(gated: None) -> None:
    """The failed response has a made-up id, so OpenAI could not find it."""
    install("context too long", "model")
    first, last = first_and_last_response(post_responses(stream=True))
    assert first["id"] == last["id"]
    assert first["id"].startswith("resp_")
    with pytest.raises(ScrimmageMockError, match=f"asks OpenAI to look up {first['id']},"):
        post_responses(previous_response_id=first["id"])
