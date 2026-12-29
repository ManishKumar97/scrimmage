"""The settings of an agent inside a web service, and the placeholders scrimmage.toml reads."""

import base64
import copy
import json
import os
import pickle
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import ACME, Project
from fakes.openai_server import FakeOpenAI
from scrimmage import bootstrap, config, plan, record, records, results, runner, state
from scrimmage.cli import main
from scrimmage.errors import ConfigError
from scrimmage.redact import REMOVED
from test_record_units import result_for

FUNCTION = '[agent]\nfunction = "acme.agent:answer"\n'
SERVICE = '[agent]\nservice = "http://127.0.0.1:8765/chat"\n'
SERVICE_WITH_BODY = SERVICE + 'body = "{question}"\n'
TEST = '\n[[test]]\nname = "t"\nquestion = "Where is order 1234?"\nexpect = ["shipped"]\n'
TOOL_MOCK = '\n[[test.mock]]\ncall = "tool:get_order"\nreturns = '

SESSION = "scrimmage-1111222233334444"
SECRET = "v4lue-from-the-environment"
# A value and a question may look like placeholders. Both are sent as they are.
TRICKY = "two words {question} ${OTHER} {session}"
QUESTION = "repeat {session} and ${HOME} and {{x}}"


def load(tmp_path: Path, text: str, env: dict[str, str] | None = None) -> config.Config:
    path = tmp_path / "scrimmage.toml"
    path.write_text(text)
    return config.load(path, env or {})


# Placeholders


@pytest.mark.parametrize(
    ("body", "sent"),
    [
        (
            '{message = "{question}", more = ["{session}", 1]}',
            {"message": QUESTION, "more": [SESSION, 1]},
        ),
        ('"Bearer ${TOKEN} {question}"', f"Bearer tt-0123456789abcdef {QUESTION}"),
        ('"${TRICKY} {question}"', f"{TRICKY} {QUESTION}"),
        ('"$${HOME} {{x}} {question}"', f"${{HOME}} {{x}} {QUESTION}"),
    ],
)
def test_the_body_is_sent_with_its_placeholders_filled_in_once(
    tmp_path: Path, body: str, sent: object
) -> None:
    env = {"TOKEN": "tt-0123456789abcdef", "TRICKY": TRICKY, "HOME": "/home/someone"}
    agent = load(tmp_path, f"{SERVICE}body = {body}\n{TEST}", env).agent
    assert config.request_body(agent, QUESTION, SESSION) == sent


def test_every_run_gets_a_new_session() -> None:
    first, second = config.new_session(), config.new_session()
    assert re.fullmatch(r"scrimmage-[0-9a-f]{16}", first)
    assert first != second


def test_a_header_is_sent_with_its_session_filled_in(tmp_path: Path) -> None:
    text = SERVICE_WITH_BODY + 'headers = {X-Session = "s {session} {{x}}"}\n' + TEST
    agent = load(tmp_path, text).agent
    assert config.request_headers(agent, SESSION) == [("X-Session", f"s {SESSION} {{x}}")]


def test_a_command_is_split_before_its_placeholders_are_filled_in(tmp_path: Path) -> None:
    command = (
        "sh -c \"awk '{print $1}' <<< '{question}'\" {session} {{question}} $${question} ${TRICKY}"
    )
    text = f"[agent]\ncommand = '''{command}'''\n{TEST}"
    agent = load(tmp_path, text, {"TRICKY": TRICKY}).agent
    assert config.command_args(agent, "a question") == [
        "sh",
        "-c",
        "awk '{print $1}' <<< 'a question'",
        "{session}",
        "{a question}",
        "${question}",
        TRICKY,
    ]


@pytest.mark.parametrize(
    ("written", "value"),
    [
        ('{"a": {"b": 1}} {{this}} {that}', '{"a": {"b": 1}} {{this}} {that}'),
        # Only $${ is an escape. scrimmage record writes a recorded $${ as $$${.
        ("$${HOME} and $$${HOME}", "${HOME} and $${HOME}"),
    ],
)
def test_a_mock_keeps_its_braces_and_escaped_placeholders(
    tmp_path: Path, written: str, value: str
) -> None:
    loaded = load(tmp_path, f"{FUNCTION}{TEST}{TOOL_MOCK}'{written}'\n", {"HOME": "/home/someone"})
    assert loaded.tests[0].mocks[0].returns == value


def test_an_unset_variable_names_its_key_and_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "scrimmage.toml"
    monkeypatch.delenv("NOT_SET_HERE", raising=False)
    header = SERVICE_WITH_BODY + 'headers = {Authorization = "Bearer ${NOT_SET_HERE}"}\n' + TEST
    mock = FUNCTION + TEST + TOOL_MOCK + '"${NOT_SET_HERE}"\n'
    for text, key in (
        (header, "[agent] headers Authorization"),
        (mock, "[[test]] 't' mock 1 returns"),
    ):
        path.write_text(text)
        assert main(["check", str(path)]) == 2
        error = capsys.readouterr().err
        assert f"{key}: ${{NOT_SET_HERE}} is not set in the environment" in error

    # An empty value counts as set.
    agent = load(tmp_path, header, {"NOT_SET_HERE": ""}).agent
    assert config.request_headers(agent, SESSION) == [("Authorization", "Bearer ")]


def test_the_row_hash_is_the_same_before_and_after_a_variable_changes(tmp_path: Path) -> None:
    """The host is put in lower case when it is read, and is still hashed as written."""
    text = (
        FUNCTION
        + TEST.replace("order 1234", "order ${ORDER}")
        + TOOL_MOCK
        + '{key = "${API_KEY}"}\n'
        + '\n[[test.mock]]\ncall = "http:${API_HOST}"\nmethod = "GET"\njson = 1\n'
    )
    hashes: set[str] = set()
    for order, key, host in (
        ("1234", "sk-live-aaaaaaaaaaaa", "API.Acme.Internal"),
        ("9999", "sk-live-bbbbbbbbbbbb", "Other.Acme.Internal"),
    ):
        loaded = load(tmp_path, text, {"ORDER": order, "API_KEY": key, "API_HOST": host})
        [test] = loaded.tests
        assert test.question == f"Where is order {order}?"
        assert test.mocks[1].call == f"http:{host.lower()}"
        hashes.add(results.row_hash(test, None, loaded.agent))
    assert len(hashes) == 1


def test_a_copied_value_keeps_its_written_form() -> None:
    value = config.Expanded(SECRET, "${TOKEN}")
    for made in (copy.copy(value), copy.deepcopy(value), pickle.loads(pickle.dumps(value))):
        assert made == SECRET
        assert config.as_written(made) == "${TOKEN}"


def test_record_reads_the_file_back_without_filling_in_a_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = (
        '[agent]\nfunction = "bot:answer"\ntools = ["bot:get_order"]\nreal = ["tool:get_order"]\n'
        + TEST.replace("order 1234", "order ${ORDER}")
    )
    (tmp_path / "bot.py").write_text("def answer(question):\n    return 'ok'\n")
    prepared, _ = record.prepare(load(tmp_path, text, {"ORDER": "1234"}), [], [])
    assert prepared is not None
    [test] = prepared.config.tests

    mock = {
        "call": "tool:get_order",
        "recorded": True,
        "args": {},
        "returns": "ref ${NOT_SET_HERE}",
    }
    saved = record.Saved(("tool:get_order", "{}"), mock, "", "w")
    recorded = record.TestRecord(test, [result_for(test)])
    recorded.written.append(record.Written(saved, 1))
    block = record.block_text(recorded, "2026-11-12")
    monkeypatch.delenv("ORDER", raising=False)
    monkeypatch.delenv("NOT_SET_HERE", raising=False)
    new_text, problem = record.spliced(
        text, prepared, [recorded], [block], "2026-11-12", "scrimmage.toml"
    )
    assert problem is None
    assert "$${NOT_SET_HERE}" in new_text


# Mistakes in placeholders, and defaults


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        (
            'body = {message = "hi"}',
            "[agent] body: must hold {question}, or the agent gets no question",
        ),
        (
            'body = "${ASK}"',
            "[agent] body: must hold {question}, or the agent gets no question",
        ),
        (
            'body = "{other} {question}"',
            "[agent] body: {other} is not a placeholder. Only {question} and {session} are read "
            "here, and {{ and }} are a brace",
        ),
        (
            'body = "${not a name} {question}"',
            "[agent] body: '${not a name}' is not a placeholder. A placeholder is ${NAME}, and "
            "$${ is a literal ${",
        ),
        (
            'body = "{question}"\nheaders = {X-Ask = "{question}"}',
            "[agent] headers X-Ask: {question} cannot go in a header. Put it in body",
        ),
        (
            'body = "{question}"\nheaders = {X-Id = "${TWO_LINES}"}',
            "[agent] headers X-Id: must be printable ASCII",
        ),
    ],
)
def test_a_bad_placeholder_in_a_request_is_refused(
    tmp_path: Path, settings: str, message: str
) -> None:
    env = {"ASK": "ask {question}", "TWO_LINES": "a\r\nX-Evil: 1"}
    with pytest.raises(ConfigError) as error:
        load(tmp_path, f"{SERVICE}{settings}\n{TEST}", env)
    assert error.value.problems == (message,)


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("python3 'bot.py {question}", "No closing quotation"),
        ("python3 bot.py {question} ${NOT_SET}", "${NOT_SET} is not set in the environment"),
    ],
)
def test_a_command_that_cannot_be_split_or_filled_in_is_refused(
    tmp_path: Path, command: str, message: str
) -> None:
    with pytest.raises(ConfigError) as error:
        load(tmp_path, f'[agent]\ncommand = "{command}"\n{TEST}')
    assert error.value.problems == (f"[agent] command: {message}",)


def test_the_waits_have_defaults(tmp_path: Path) -> None:
    def waits(settings: str) -> tuple[float, float, float]:
        loaded = load(tmp_path, SERVICE_WITH_BODY + settings + TEST)
        only_config: Any = SimpleNamespace(config=loaded)
        ready = runner.Runner.ready_s(only_config)
        return ready, loaded.agent.record_grace_s, loaded.agent.record_wait_s

    assert waits("") == (30.0, 5.0, 10.0)
    assert waits("ready_timeout = 600\nrecord_grace_s = 0\nrecord_wait_s = 7\n") == (600.0, 0, 7.0)


def test_parallel_defaults_to_one_for_a_service_and_four_for_a_function_agent(
    tmp_path: Path,
) -> None:
    assert load(tmp_path, SERVICE_WITH_BODY + TEST).agent.parallel == 1
    assert load(tmp_path, FUNCTION + TEST).agent.parallel == 4


def test_record_and_init_probe_refuse_a_service(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "scrimmage.toml"
    path.write_text(SERVICE_WITH_BODY + TEST)
    assert main(["record", str(path)]) == 2
    error = capsys.readouterr().err
    assert "scrimmage record does not work with an agent inside a web service" in error

    draft = tmp_path / "draft.toml"
    probe = ["init", str(tmp_path), "--probe", "http://127.0.0.1:8765/chat", "--out", str(draft)]
    assert main(probe) == 2
    assert "init --probe does not work with" in capsys.readouterr().err


@pytest.mark.parametrize(
    "error",
    [
        # A user that is not root cannot open the file at all, as happens in a container.
        PermissionError(13, "Permission denied"),
        records.Refused("token: is owned by another user, so it is not read"),
    ],
)
def test_a_token_file_of_another_user_names_both_uids_and_the_user_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    token = tmp_path / "token"
    token.write_text("x" * 40)
    owner = os.getuid()
    # With the right owner the reason is another one, so the error stays as it is.
    assert bootstrap.other_owner(str(token), error) == str(error)
    monkeypatch.setattr(os, "getuid", lambda: owner + 1)
    message = bootstrap.other_owner(str(token), error)
    assert f"owned by uid {owner} and this process runs as uid {owner + 1}" in message
    assert "set user: to the file owner's uid and gid" in message


# Values from the environment stay out of messages, records and results


FAULT = '\n[[test.fault]]\ncall = "tool:t"\nwhen = "first 1"\n'
MISTAKES = {
    "answer": FUNCTION + 'answer = "${V}"\n' + TEST,
    "real": FUNCTION + 'real = ["${V}"]\n' + TEST,
    "tools": FUNCTION + 'tools = ["${V}"]\n' + TEST,
    "model_hosts": FUNCTION + 'model_hosts = [{host = "${V}/x", provider = "openai"}]\n' + TEST,
    "background_real": SERVICE_WITH_BODY + 'background_real = ["${V}"]\n' + TEST,
    "service": '[agent]\nservice = "${V}"\nbody = "{question}"\n' + TEST,
    "function": '[agent]\nfunction = "${V}"\n' + TEST,
    "command": '[agent]\ncommand = "${V}"\n' + TEST,
    "mock call": FUNCTION + TEST + '\n[[test.mock]]\ncall = "${V}"\nreturns = 1\n',
    "mock method": FUNCTION
    + TEST
    + '\n[[test.mock]]\ncall = "http:a.test"\nmethod = "${V}"\njson = 1\n',
    "mock type": FUNCTION + TEST + TOOL_MOCK + '1\ntype = "${V}"\n',
    "fault do": FUNCTION + TEST + FAULT + 'do = "${V}"\n',
    "fault raises": FUNCTION + TEST + FAULT + 'do = "error"\nraises = "${V}"\n',
}


def test_a_mistake_never_quotes_a_part_of_a_long_value(tmp_path: Path) -> None:
    token = "tok-" + "".join(chr(97 + i * 7 % 26) for i in range(96))
    path = tmp_path / "scrimmage.toml"
    path.write_text(FUNCTION + 'children = "${SHOP_TOKEN}"\n' + TEST)
    with pytest.raises(ConfigError) as error:
        config.load(path, {"SHOP_TOKEN": token})
    assert "children" in str(error.value)
    assert token[:12] not in str(error.value)


@pytest.mark.parametrize("text", MISTAKES.values(), ids=MISTAKES)
def test_a_mistake_never_quotes_a_value_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    monkeypatch.setenv("V", SECRET)
    path = tmp_path / "scrimmage.toml"
    path.write_text(text)
    for options in ([], ["--json"]):
        assert main(["check", str(path), *options]) == 2
        output = capsys.readouterr()
        assert SECRET not in output.out + output.err


@pytest.mark.parametrize(
    ("agent", "written"),
    [
        ('command = "python3 bot.py --key ${KEY} {question}"\n', "--key ${KEY}"),
        ('service = "http://127.0.0.1:${PORT}/${KEY}"\nbody = "{question}"\n', "${PORT}/${KEY}"),
    ],
)
def test_check_json_shows_the_entry_as_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    agent: str,
    written: str,
) -> None:
    monkeypatch.setenv("KEY", SECRET)
    monkeypatch.setenv("PORT", "8765")
    (tmp_path / "bot.py").write_text("print('x')\n")
    path = tmp_path / "scrimmage.toml"
    path.write_text(f"[agent]\n{agent}{TEST}")
    assert main(["check", str(path), "--json"]) == 0
    output = capsys.readouterr().out
    assert written in json.loads(output)["summary"]["entry"]["value"]
    assert SECRET not in output


@pytest.mark.slow
def test_an_expanded_value_never_reaches_a_record_a_blob_the_summary_or_result_json(
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    fake_openai: Callable[..., FakeOpenAI],
) -> None:
    """The agent's process writes the mock's value, and the runner writes the other three."""
    secrets = {
        "IN_MOCK": "s3cr3t-value-0123456789",
        "IN_NAME": "name-0123456789abcd",
        "IN_EXPECT": "expect-0123456789ab",
        "IN_FORBID": "forbid-0123456789ab",
    }
    for name, secret in secrets.items():
        monkeypatch.setenv(name, secret)
    project.edit('returns = "shipped, Oct 30"', 'returns = "shipped, Oct 30, ref ${IN_MOCK}"')
    project.edit('name     = "order-status"', 'name     = "order-${IN_NAME}"')
    project.edit(
        'expect   = ["shipped", ["Oct 30", "October 30"]]',
        'expect   = ["shipped", ["Oct 30", "${IN_EXPECT}"]]\nforbid = ["${IN_FORBID}"]',
    )
    model = fake_openai(ACME)
    result = project.test(model)
    assert result.finished, result.out
    assert secrets["IN_MOCK"] in json.dumps(model.requests)

    [result_file] = (project.root / "scrimmage-runs").glob("*/result.json")
    files = [path for path in result_file.parent.rglob("*") if path.is_file()]
    assert {".json", ".jsonl", ".log"} <= {path.suffix for path in files}
    assert "blobs" in {path.parent.name for path in files}
    outputs = {str(path): path.read_bytes() for path in files}
    assert any(REMOVED.encode() in output for output in outputs.values())

    outputs["test"] = (result.out + result.err).encode()
    for options in ([], ["--json"]):
        main(["show", str(result_file.parent), *options])
        shown = project.capsys.readouterr()
        assert "order-" in shown.out
        outputs[f"show {options}"] = (shown.out + shown.err).encode()
    for secret in secrets.values():
        for name, output in outputs.items():
            assert secret.encode() not in output, name
            assert base64.b64encode(secret.encode())[2:-2] not in output, name


def test_two_runs_with_different_scrub_lists_remove_only_their_own() -> None:
    lines: list[dict[str, Any]] = []

    class Sink:
        def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
            lines.append(line)
            return True

    def run_with(secret: str) -> state.RunState:
        run_plan = plan.Plan("run", "t", "b", (), (), (), ("tool:*",), 60.0, scrub=(secret,))
        return state.RunState(run_plan, Sink(), [])

    one, two = "first-secret-value", "second-secret-value"
    runs = [run_with(one), run_with(two)]
    for run in runs:
        call = run.begin("lookup", {"q": f"{one} {two}"})
        run.finish(call, result=f"{one} and {two}")
    first, second = (line for line in lines if "call" in line)
    assert first["result"]["preview"] == f"{REMOVED} and {two}"
    assert second["result"]["preview"] == f"{one} and {REMOVED}"
    assert one not in json.dumps(first) and two not in json.dumps(second)
