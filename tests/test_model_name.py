"""A fault on one named model, for an agent that calls two models with the real openai library."""

import json
import sys
from collections.abc import Callable
from typing import Any

import pytest

from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import config
from scrimmage.plan import Row
from scrimmage.runner import RunResult, unused_model

pytestmark = pytest.mark.slow

Fake = Callable[..., FakeOpenAI]

# The two models acme/routed.py calls. The router goes first, then the main model.
ROUTER, MAIN = "gpt-4o-mini", "gpt-4.1"
ROUTER_EMBEDDING, MAIN_EMBEDDING = "text-embedding-3-small", "text-embedding-3-large"


def write_project(project: Project, how: str, expect: str = "Hello") -> None:
    """Test acme/routed.py with no faults yet. It reads from the question how to call the models."""
    project.toml.write_text(
        f"""[agent]
function = "acme.routed:answer"
runs = 1
model_hosts = [{{host = "127.0.0.1", provider = "openai"}}]

[[test]]
name = "routed"
question = "{how}: Say hello"
expect = ["{expect}"]
"""
    )


def add_fault(project: Project, model: str | None, when: str, call: str = "model") -> None:
    model_line = f'model = "{model}"\n' if model else ""
    with project.toml.open("a") as toml:
        toml.write(
            f'[[test.fault]]\ncall = "{call}"\n{model_line}do = "status 429"\n'
            f'when = "{when}"\nforbid = ["never said"]\n'
        )


def lines_of_row(result: Result, row: str) -> list[dict[str, Any]]:
    return next(lines for lines in result.records() if lines[-1]["row"] == row)


def summary_of_row(result: Result, row: str) -> dict[str, Any]:
    return lines_of_row(result, row)[-1]["summary"]


def model_calls(result: Result, row: str) -> list[tuple[str, str, int]]:
    """The model, what happened and the retry number of each model call in this row."""
    lines = lines_of_row(result, row)
    return [(x["model"], x["action"], x["retry"]) for x in lines if x.get("kind") == "model"]


# Only the named model fails


@pytest.mark.parametrize(
    ("how", "replies", "expect", "when"),
    [
        ("chat", {"replies": ["chat_answer"]}, "Hello", "first 3"),
        ("chat async", {"replies": ["chat_answer"]}, "Hello", "requests 1"),
        ("chat stream", {"replies": ["chat_stream"]}, "Hello", "first 3"),
        ("responses", {"replies": [], "response": "response_text"}, "grove", "first 3"),
        ("responses async stream", {"replies": [], "response": "response_stream"}, "Hi", "first 3"),
        ("embeddings", {"replies": [], "embedding": "embedding"}, "numbers", "first 3"),
    ],
)
def test_a_fault_fails_the_named_model_and_not_the_other(
    project: Project,
    fake_openai: Fake,
    how: str,
    replies: dict[str, Any],
    expect: str,
    when: str,
) -> None:
    router, main, call = ROUTER, MAIN, "model"
    if how == "embeddings":
        router, main, call = ROUTER_EMBEDDING, MAIN_EMBEDDING, "model:*/embeddings"
    write_project(project, how, expect)
    add_fault(project, main, when, call)
    fake = fake_openai(**replies)
    result = project.test(fake)
    assert result.finished, result.out + result.err
    # The library retries twice, and the fault meets each retry.
    assert model_calls(result, "fault 1") == [
        (router, "real", 0),
        (main, "fault", 0),
        (main, "fault", 1),
        (main, "fault", 2),
    ]
    assert summary_of_row(result, "fault 1")["answer"] == "error: RateLimitError"
    # Both calls of the baseline, then only the router. A faulted call is never sent.
    assert [request["model"] for request in fake.requests] == [router, main, router]


def test_a_fault_on_one_model_works_for_an_agent_started_by_a_command(
    project: Project, fake_openai: Fake
) -> None:
    (project.root / "route.py").write_text(
        "import sys\nfrom acme.routed import answer\nprint(answer(sys.argv[1]))\n"
    )
    write_project(project, "chat")
    command = f'command = "{sys.executable} route.py {{question}}"'
    project.edit('function = "acme.routed:answer"', command)
    add_fault(project, MAIN, "first 3")
    result = project.test(fake_openai(["chat_answer"]))
    assert result.finished, result.out + result.err
    assert model_calls(result, "fault 1") == [
        (ROUTER, "real", 0),
        (MAIN, "fault", 0),
        (MAIN, "fault", 1),
        (MAIN, "fault", 2),
    ]


def test_calls_to_the_other_model_are_not_counted(project: Project, fake_openai: Fake) -> None:
    write_project(project, "loop")
    add_fault(project, MAIN, "requests 2")
    result = project.test(fake_openai(["chat_answer"]))
    assert result.finished, result.out + result.err
    assert model_calls(result, "fault 1") == [
        (ROUTER, "real", 0),
        (MAIN, "fault", 0),
        (ROUTER, "real", 0),
        (MAIN, "fault", 0),
        (ROUTER, "real", 0),
        (MAIN, "real", 0),
    ]
    faults = [line["fault"]["n"] for line in lines_of_row(result, "fault 1") if line.get("fault")]
    assert faults == [1, 2]
    assert summary_of_row(result, "fault 1")["answer"].endswith("How can I assist you today?")


def test_retries_are_counted_right_when_both_models_are_called_at_once(
    project: Project, fake_openai: Fake
) -> None:
    write_project(project, "parallel")
    add_fault(project, MAIN, "requests 1")
    result = project.test(fake_openai(["chat_answer"]))
    assert result.finished, result.out + result.err
    # The two models may be called in either order, so the calls are sorted.
    assert sorted(model_calls(result, "fault 1")) == [
        (MAIN, "fault", 0),
        (MAIN, "fault", 1),
        (MAIN, "fault", 2),
        (ROUTER, "real", 0),
    ]
    answer = summary_of_row(result, "fault 1")["answer"]
    assert answer == "Hello! How can I assist you today? | error: RateLimitError"


def test_each_row_fails_its_own_model_and_the_table_names_it(
    project: Project, fake_openai: Fake
) -> None:
    write_project(project, "chat")
    add_fault(project, MAIN, "first 1")
    add_fault(project, ROUTER, "first 1")
    add_fault(project, None, "first 1")
    result = project.test(fake_openai(["chat_answer"]))
    assert f"model {MAIN} status 429 first 1" in result.out
    assert f"model {ROUTER} status 429 first 1" in result.out
    assert "model status 429 first 1" in result.out

    router_fails = [(ROUTER, "fault", 0), (ROUTER, "real", 1), (MAIN, "real", 0)]
    assert model_calls(result, "fault 1") == [
        (ROUTER, "real", 0),
        (MAIN, "fault", 0),
        (MAIN, "real", 1),
    ]
    assert model_calls(result, "fault 2") == router_fails
    # A fault that names no model fails the first call to any model.
    assert model_calls(result, "fault 3") == router_fails


# A fault that never fired is no result, and the report says which models were called


def test_a_fault_on_a_model_the_agent_never_calls_gives_no_result(
    project: Project, fake_openai: Fake
) -> None:
    dated_name = "gpt-4.1-2025-04-14"
    write_project(project, "chat")
    add_fault(project, dated_name, "first 3")
    result = project.test(fake_openai(["chat_answer"]))
    assert model_calls(result, "fault 1") == [(ROUTER, "real", 0), (MAIN, "real", 0)]
    assert result.code == 2
    assert "routed fault 1: no result: the fault never fired" in result.out
    assert (
        f"no call used the model {dated_name!r}; these calls used {MAIN!r}, {ROUTER!r}"
        in result.out
    )
    summary = summary_of_row(result, "fault 1")
    assert (summary["judged"], summary["left_out"]) == ("left out", "the fault did not fire")


def test_the_report_leaves_out_calls_of_another_kind(project: Project, fake_openai: Fake) -> None:
    write_project(project, "embeddings", "numbers")
    add_fault(project, MAIN, "first 3")  # on chat calls, and this agent makes none
    result = project.test(fake_openai([], embedding="embedding"))
    assert result.code == 2
    assert f"no call used the model {MAIN!r}; no such call was made" in result.out


def test_a_call_from_a_child_process_is_not_reported_as_never_made(
    project: Project, fake_openai: Fake
) -> None:
    write_project(project, "child")
    add_fault(project, MAIN, "first 3")
    result = project.test(fake_openai(["chat_answer"]))
    assert result.code == 2
    assert "no call used the model" not in result.out
    assert f"calls used the model {MAIN!r}, yet the fault did not fire" in result.out
    assert "unless [agent] children is true" in result.out


MAIN_FAULT = config.Fault("model", "status 429", "first 3", model=MAIN)


def run_result(outcome: str, *models: str) -> RunResult:
    """A run that called these models and in which the fault never fired."""
    row = Row(config.Test("routed", "q", (("a",),), (), (MAIN_FAULT,)), "fault 1", MAIN_FAULT)
    calls = {("model:openai", model) for model in models}
    return RunResult("run-1", row, outcome, None, False, {}, models=calls)


def test_a_refused_call_to_the_model_is_not_reported_as_never_made() -> None:
    reason = unused_model(MAIN_FAULT, [run_result("refused call", MAIN)])
    assert reason is not None
    assert reason.startswith(f"calls used the model {MAIN!r}, yet the fault did not fire")


@pytest.mark.parametrize(
    "runs",
    [
        [run_result("answered", "")],
        [run_result("answered", ROUTER), run_result("refused call")],
    ],
    ids=["a call with no name", "one run stopped early"],
)
def test_the_report_does_not_guess_that_a_model_was_never_called(runs: list[RunResult]) -> None:
    assert unused_model(MAIN_FAULT, runs) is None


# A request with no model name, as a stored prompt sends


def test_a_request_with_no_model_name_is_refused_when_a_fault_names_a_model(
    project: Project, fake_openai: Fake
) -> None:
    write_project(project, "stored", "grove")
    project.edit("runs = 1", 'runs = 1\nmax_cost_usd = "none"')  # no name means no price
    add_fault(project, MAIN, "always", "model:openai")
    fake = fake_openai(["chat_answer"], response="response_text")
    result = project.test(fake)
    assert result.code == 2
    calls = [line for line in lines_of_row(result, "fault 1") if line.get("kind") == "model"]
    assert [(call["action"], call.get("reason")) for call in calls] == [
        ("real", None),
        ("refused", "unreadable_model"),
    ]
    assert fake.paths.count("/v1/responses") == 1  # from the baseline
    assert "has no model name Scrimmage can read" in result.out
    summary = summary_of_row(result, "fault 1")
    assert (summary["outcome"], summary["judged"]) == ("refused call", "left out")
    table_row = next(line for line in result.out.splitlines() if " fault 1 " in line)
    assert table_row.endswith("no result")
    # Nobody knows which model it was, so the report must not say.
    assert "no call used the model" not in result.out
    assert "yet the fault did not fire" not in result.out
    assert ": None" not in result.out


def test_a_request_with_no_model_name_runs_when_the_empty_name_has_a_price(
    project: Project, fake_openai: Fake
) -> None:
    write_project(project, "stored", "grove")
    with project.toml.open("a") as toml:
        toml.write('\n[agent.prices]\n"" = {input = 2.0, output = 8.0}\n')
    result = project.test(fake_openai(["chat_answer"], response="response_text"))
    assert result.code == 0, result.out
    assert model_calls(result, "baseline") == [(ROUTER, "real", 0), ("", "real", 0)]


# How the report prints model names


def call_models(project: Project, fake_openai: Fake, names: list[str], faulted: str) -> Result:
    """Call each model, under a fault on another one. The names are written as JSON text."""
    write_project(project, "raw", "sent")
    project.edit("runs = 1", 'runs = 1\nmax_cost_usd = "none"')
    (project.root / "names.json").write_text(json.dumps(names))
    add_fault(project, faulted, "first 3")
    return project.test(fake_openai(["chat_answer"]))


def test_a_strange_model_name_cannot_fake_or_break_the_report(
    project: Project, fake_openai: Fake
) -> None:
    fake_line = "gpt-4.1\\u001b[31mRED\\nFAKE: exit 0 PASS"
    cannot_be_printed = "bad\\ud800name"
    result = call_models(project, fake_openai, [fake_line, cannot_be_printed], MAIN)
    assert result.code == 2
    assert "\x1b" not in result.out
    assert not any(line.startswith("FAKE") for line in result.out.splitlines())
    assert (
        r"these calls used 'bad\ud800name', 'gpt-4.1\x1b[31mRED\nFAKE: exit 0 PASS'" in result.out
    )
    assert "the fault never fired in any run" in result.out


def test_a_long_list_of_models_is_cut_with_a_count(project: Project, fake_openai: Fake) -> None:
    names = [f"model-{number:02}" for number in range(12)]
    result = call_models(project, fake_openai, names, MAIN)
    line = next(line for line in result.out.splitlines() if "no call used the model" in line)
    assert line.endswith("'model-04' and 7 more")
    assert "model-05" not in line


def test_only_a_very_long_model_name_is_cut_and_keeps_both_ends(
    project: Project, fake_openai: Fake
) -> None:
    faulted = "team-gateway/" + "main-answer-model-" * 14 + "v2"
    bedrock_name = (
        "arn:aws:bedrock:us-east-1:123456789012:inference-profile/"
        "us.acme.main-answer-model-2026-11-prod1-v1:0"
    )
    very_long = "x" * 200_000 + "-v1:0"
    result = call_models(project, fake_openai, [bedrock_name, very_long], faulted)
    line = next(line for line in result.out.splitlines() if "no call used the model" in line)
    # The name in the fault is the user's own, so it is never cut.
    assert f"no call used the model {faulted!r}; these calls used {bedrock_name!r}, 'xxx" in line
    assert "xxx...xxx" in line
    assert line.endswith("xxx-v1:0'")
    assert len(line) < 700


def test_a_model_name_that_does_not_fit_the_table_is_shown_below_it(
    project: Project, fake_openai: Fake
) -> None:
    write_project(project, "chat")
    project.edit('name = "routed"', f'name = "{"routed-" * 16}"')
    long_name = "main-model-alias-from-the-team-gateway-used-for-answers"
    add_fault(project, long_name, "first 3", "model:openai")
    result = project.test(fake_openai(["chat_answer"]))
    lines = result.out.splitlines()
    table = [line for line in lines if " baseline " in line or " fault 1 " in line]
    assert table
    assert all(len(line) <= 120 for line in table)
    assert not any(long_name in line for line in table)
    full_name = next(line for line in lines if line.startswith("full name:") and "fault 1" in line)
    assert f"model:openai {long_name} status 429 first 3" in full_name
