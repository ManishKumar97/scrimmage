"""Parts of scrimmage record that are tested without running an agent."""

import dataclasses
import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest

from scrimmage import config as settings
from scrimmage import record, state, toml_write
from scrimmage.judge import RunJudgement
from scrimmage.plan import Row
from scrimmage.runner import RunResult

AGENT = """# leading comment
[agent]
function = "bot:answer"
tools    = ["bot:get_order", "bot:other"]
real     = ["tool:get_order"]
"""
FILE = f"""{AGENT}
[[test]]
name     = "one"
question = "q"
expect   = ["ok"]

# scrimmage record, 2026-11-01, run-a: tool:get_order, 1 call.
[[test.mock]]
call    = "tool:get_order"
returns = [
    [1, 2]
]

[[test.mock]]
call    = "tool:other"
returns = "kept"

# about the second test
[[test]]
name     = "two"
question = "q"
expect   = ["ok"]
"""


def loaded(tmp_path: Path, text: str = FILE) -> settings.Config:
    path = tmp_path / "scrimmage.toml"
    path.write_text(text)
    (tmp_path / "bot.py").write_text(
        "def answer(q):\n    return 'ok'\ndef get_order(o):\n    return o\n"
    )
    return settings.load(path)


def result_for(test: settings.Test) -> RunResult:
    return RunResult(
        "run-1", Row(test, "baseline", None), "answered", "ok", None, {}, judgement=RunJudgement()
    )


# Which calls become mocks.


UNSAVABLE = {"code": "unsavable", "why": "returns: a bytes, which a mock cannot hold"}


def real_call(call: str, call_id: int, **fields: object) -> dict[str, object]:
    """Build the line of a call that ran for real."""
    kind = call.split(":")[0]
    line = {"call": call, "kind": kind, "action": "real", "call_id": call_id, "proc": {"pid": 1}}
    return {**line, **fields}


def save_value(folder: Path) -> dict[str, object]:
    """Save arguments and a reply that a mock can copy, both an empty dict."""
    (folder / "blobs").mkdir(exist_ok=True)
    (folder / "blobs" / "empty").write_text("{}")
    saved = {"sha256": "empty", "bytes": 2}
    return {"value": saved, "args": saved}


def written_calls(found: record.TestRecord) -> list[object]:
    return [mock.saved.fields["call"] for mock in found.written]


def listed_calls(found: record.TestRecord) -> list[tuple[str, str]]:
    return [(entry.call, entry.code) for entry in found.manual.values()]


@pytest.mark.parametrize(
    "label",
    [
        "model:openai",
        "model:openai/embeddings",
        "model:openai/moderations",
        "model:openai/responses",
    ],
)
def test_a_model_call_is_never_written_and_its_tool_is_never_mocked_whole(
    tmp_path: Path, label: str
) -> None:
    test = loaded(tmp_path).tests[1]
    result = result_for(test)
    value = save_value(tmp_path)
    lines = [
        real_call("tool:plain", 1, recorded=value),
        real_call("tool:asks_model", 2, recorded=value),
        real_call(label, 3, parent=2),
        real_call("tool:asks_model_for_a_pdf", 4, recorded=UNSAVABLE),
        real_call(label, 5, parent=4),
        real_call(label, 6),
    ]
    found = record.Recorder(test, [result], tmp_path).run([(result, lines)], [])
    assert written_calls(found) == ["tool:plain"]
    assert listed_calls(found) == [
        ("tool:asks_model", "model_inside"),
        ("tool:asks_model_for_a_pdf", "model_inside"),
    ]


def test_a_tool_and_its_web_request_are_both_listed_when_neither_can_be_written(
    tmp_path: Path,
) -> None:
    test = loaded(tmp_path).tests[1]
    result = result_for(test)
    lines = [
        real_call("tool:get_pdf", 1, recorded=UNSAVABLE),
        real_call("http:localhost", 2, parent=1, recorded=UNSAVABLE),
    ]
    found = record.Recorder(test, [result], tmp_path).run([(result, lines)], [])
    assert written_calls(found) == []
    assert listed_calls(found) == [("http:localhost", "unsavable"), ("tool:get_pdf", "unsavable")]


def test_a_call_is_never_matched_to_a_tool_of_another_run(tmp_path: Path) -> None:
    """Call ids start again in every run."""
    test = loaded(tmp_path).tests[1]
    first = result_for(test)
    second = dataclasses.replace(first, run="run-2")
    value = save_value(tmp_path)
    first_lines = [
        real_call("tool:asks_model", 1, recorded=value),
        real_call("model:openai", 2, parent=1),
    ]
    second_lines = [real_call("tool:plain", 1, recorded=value)]
    recorder = record.Recorder(test, [first, second], tmp_path)
    found = recorder.run([(first, first_lines), (second, second_lines)], [])
    assert written_calls(found) == ["tool:plain"]
    assert listed_calls(found) == [("tool:asks_model", "model_inside")]


@pytest.mark.parametrize("kind", ["tool", "http", "mcp"])
def test_a_call_that_a_fault_touched_is_never_recordable(tmp_path: Path, kind: str) -> None:
    test = loaded(tmp_path).tests[0]
    recorder = record.Recorder(test, [result_for(test)], tmp_path)
    call = {"call": f"{kind}:x", "kind": kind, "recorded": {}}
    assert recorder.recordable(record.Node({**call, "action": "real"}))
    assert not recorder.recordable(record.Node({**call, "action": "fault", "under": "real"}))


def test_only_replies_that_are_data_are_written() -> None:
    statuses = [200, 204, 301, 401, 403, 404, 407, 408, 409, 422, 429, 500, 503]
    written = [status for status in statuses if record.data_status(status)]
    assert written == [200, 204, 404, 409, 422]


# The file record writes.


def new_mock(call: str, args: dict[str, object]) -> record.Written:
    fields: dict[str, object] = {"call": call, "recorded": True, "args": args, "returns": "new"}
    return record.Written(record.Saved((call, str(args)), fields, "new", call), calls=1)


def add_mock(
    tmp_path: Path, text: str, mock: record.Written, refresh: list[str] | None = None
) -> tuple[str, str | None]:
    """Add a mock to the first test and return the new file, and why it was refused if it was."""
    plan, problems = record.prepare(loaded(tmp_path, text), [], refresh or [])
    if plan is None:
        raise ValueError(problems)
    records = [record.TestRecord(test, [result_for(test)]) for test in plan.config.tests]
    records[0].written.append(mock)
    blocks = [record.block_text(found, "2026-11-08") for found in records]
    return record.spliced(text, plan, records, blocks, "2026-11-08", "scrimmage.toml")


def test_refresh_takes_out_the_mock_and_its_comment_and_keeps_everything_else(
    tmp_path: Path,
) -> None:
    text, problem = add_mock(tmp_path, FILE, new_mock("tool:get_order", {}), ["tool:get_order"])
    assert problem is None  # the line [1, 2] in the old mock was not read as a table
    assert tomllib.loads(text)["test"][0]["mock"] == [
        {"call": "tool:other", "returns": "kept"},
        {"call": "tool:get_order", "recorded": True, "args": {}, "returns": "new"},
    ]
    assert "2026-11-01" not in text
    # Comments stay with what they describe.
    assert text.startswith("# leading comment\n# Written by scrimmage record from scrimmage.toml")
    assert text.index('"new"') < text.index("# about the second test\n[[test]]")


@pytest.mark.parametrize(
    ("tests", "reason"),
    [
        (
            '\n[[test]]\nname = "one"\nquestion = """\n[[test]]\n"""\nexpect = ["ok"]\n',
            "cannot be told apart",
        ),
        # The quoted header hides the second test, so the mock would land inside its question.
        (
            '\n[[test]]\nname = "one"\nquestion = "q"\nexpect = ["ok"]\n'
            '\n[["test"]]\nname = "two"\nquestion = """\n[[test]]\n"""\nexpect = ["ok"]\n',
            "reading it back differed",
        ),
    ],
    ids=["one header too many", "mock inside a string"],
)
def test_a_file_with_a_test_header_inside_a_string_is_refused(
    tmp_path: Path, tests: str, reason: str
) -> None:
    _, problem = add_mock(tmp_path, AGENT + tests, new_mock("tool:get_order", {}))
    assert problem is not None and reason in problem


def test_a_mock_that_could_never_answer_is_a_bug(tmp_path: Path) -> None:
    # The mock of tool:other in the file has no args, so it answers every call first.
    with pytest.raises(toml_write.WriterBug, match="can never answer"):
        add_mock(tmp_path, FILE, new_mock("tool:other", {"x": 1}))


def test_two_mocks_that_answer_the_same_call_are_a_bug(tmp_path: Path) -> None:
    text = FILE.replace("returns = [", "args = {id = 1}\nreturns = [")
    with pytest.raises(toml_write.WriterBug, match="answer the same call"):
        add_mock(tmp_path, text, new_mock("tool:get_order", {"id": 1}))
    # 1 and 1.0 are different arguments.
    _, problem = add_mock(tmp_path, text, new_mock("tool:get_order", {"id": 1.0}))
    assert problem is None


def test_a_call_listed_for_the_user_is_only_a_comment_in_the_file() -> None:
    entry = record.ManualEntry("tool:x", "raised", "why\n[[test.fault]]", None, None)
    text = record.skeleton(entry)
    assert '# call    = "tool:x"' in text
    assert all(line.startswith("#") for line in text.splitlines())


def test_the_size_warning_starts_above_1000_added_lines() -> None:
    assert record.batch_warning(1000) is None
    assert "1001 lines" in (record.batch_warning(1001) or "")


# Runs that end early and values that are lost.


def test_a_run_another_run_stopped_is_not_an_infrastructure_error(tmp_path: Path) -> None:
    test = loaded(tmp_path).tests[1]
    result = dataclasses.replace(result_for(test), outcome="stopped")
    found = record.TestRecord(test, [result], trouble="another run stopped this one")
    messages: list[tuple[str, str]] = []
    assert record.test_code(found, messages) == 0
    assert [kind for kind, _ in messages] == ["notes"]


def test_a_lost_saved_value_names_the_burst_and_what_to_do() -> None:
    with pytest.raises(record.Incomplete, match=r"burst of calls.*fewer calls at once"):
        record.blob_data(Path("/nowhere"), {"unsaved": True, "sha256": "x"})


def test_a_call_waits_for_room_only_while_recording_and_only_up_to_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink = Mock()
    sink.put_blob.side_effect = [False, False, True]
    assert state.handed_over(sink, "sha", b"", wait=True) is True

    sink.put_blob.side_effect = [False, True]
    assert state.handed_over(sink, "sha", b"", wait=False) is False

    monkeypatch.setattr(state, "BLOB_WAIT_S", 0.01)
    sink.put_blob.side_effect = None
    sink.put_blob.return_value = False
    assert state.handed_over(sink, "sha", b"", wait=True) is False
