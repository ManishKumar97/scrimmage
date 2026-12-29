"""The parts of the Scrimmage MCP server that need no process, tested by calling them directly.

tests/test_mcp_server.py tests the running server.
"""

import json
from pathlib import Path
from typing import Any, cast

import jsonschema
import pytest

from conftest import Project
from report_cases import CASES
from scrimmage import cli, mcp_server, runner
from show_cases import case_result, write_folder

RUN_ID = "run-0123456789ab"
PROBE = "acme.agent:answer"


def make_server(root: Path) -> mcp_server.Scrimmage:
    options = ["--root", str(root), "--config", "scrimmage.toml", "--allow-probe"]
    return mcp_server.Scrimmage(mcp_server.settings_from(options))


@pytest.mark.parametrize("command", mcp_server.COMMANDS)
def test_an_output_schema_holds_the_shipped_definitions_its_command_needs(command: str) -> None:
    schema = mcp_server.OUTPUT_SCHEMAS[command]
    jsonschema.Draft202012Validator.check_schema(schema)
    assert schema["type"] == "object"  # older versions of MCP require it

    shipped = mcp_server.cli_schema()["$defs"]
    definitions = cast(dict[str, object], schema["$defs"])
    assert definitions == {name: shipped[name] for name in definitions}
    # The two rules every document must fit, and all that they refer to, but nothing more.
    assert schema["allOf"] == [{"$ref": "#/$defs/envelope"}, {"$ref": f"#/$defs/{command}"}]
    assert mcp_server.references(schema) == set(definitions)


@pytest.mark.parametrize(
    ("tool", "arguments", "named"),
    [
        ("schema", {}, "no tool is named 'schema'"),
        ("check", {"bogus": 1}, "bogus"),
        ("test", {"max_cost_usd": 1}, "max_cost_usd"),
        ("test", {"compare": 3}, "compare"),
        ("test", {"compare": ""}, "compare"),
        ("init", {"folder": "x" * 1025}, "folder"),
        ("init", {"probe": f"{PROBE}\n"}, "probe"),
        ("show", {"run": "run-1"}, "run"),
        ("show", {"run": f"{RUN_ID}\n"}, "run"),
        ("record", {"runs": 0}, "runs"),
        ("record", {"runs": 1.5}, "runs"),
        ("record", {"tests": "t"}, "tests"),
        ("record", {"tests": ["a", "a"]}, "tests"),
        ("record", {"tests": ["t"] * 101}, "tests"),
        ("record", {"tests": ["-x"]}, r"tests\.0"),
        ("record", {"refresh": ["a\nb"]}, r"refresh\.0"),
    ],
)
def test_a_wrong_input_is_refused_by_name(
    tool: str, arguments: dict[str, Any], named: str, tmp_path: Path
) -> None:
    with pytest.raises(mcp_server.Refused, match=named):
        make_server(tmp_path).checked(tool, arguments)


def test_each_input_becomes_a_full_path_or_the_value_of_an_option(tmp_path: Path) -> None:
    """A value on its own that is not a full path could be read as an option."""
    calls: dict[str, dict[str, Any]] = {
        "check": {},
        "test": {"compare": "x"},
        "record": {"tests": ["a", "b"], "refresh": ["c"], "runs": 2},
        "init": {"folder": "x", "probe": PROBE},
        "show": {"target": "x", "run": RUN_ID, "compare": "y"},
    }
    config, x, y = (str(tmp_path / name) for name in ("scrimmage.toml", "x", "y"))
    server = make_server(tmp_path)
    assert {
        tool: server.argv(tool, server.checked(tool, arguments))
        for tool, arguments in calls.items()
    } == {
        "check": [config],
        "test": [config, f"--compare={x}"],
        "record": [config, "--test=a", "--test=b", "--refresh=c", "--runs=2"],
        "init": [x, f"--out={config}", f"--probe={PROBE}"],
        "show": [x, f"--run={RUN_ID}", f"--compare={y}"],
    }


def test_a_path_inside_the_root_is_accepted(tmp_path: Path) -> None:
    (tmp_path / "runs").mkdir()
    (tmp_path / "link").symlink_to("runs")
    longest_name = "é" * 127  # 254 bytes, and a name may have 255
    for path, expected in {
        "sub/../x": "x",
        str(tmp_path / "x"): "x",
        str(tmp_path): "",
        longest_name: longest_name,
        "link/x": "runs/x",
        "link": "link",  # stays a link, so that show can refuse it
    }.items():
        assert mcp_server.inside(path, tmp_path) == tmp_path / expected


def test_the_project_and_home_folders_are_shortened_in_every_value() -> None:
    shorten = mcp_server.path_rule(["/home/u/app", "/srv/link-to-app"], ["/home/u"])
    document = {
        "records": "/home/u/app/scrimmage-runs/T",
        "/home/u/app/key": "a key stays as it is",
        "runs": [{"log_tail": {"path": "/home/u/app/run-1.log"}}, 3, None],
        "earlier": "/srv/link-to-app/scrimmage-runs/S",
        "infra": [{"message": "cannot read /home/u/.config/x: denied"}],
    }
    assert mcp_server.forwarded(document, shorten) == {
        "records": "./scrimmage-runs/T",
        "/home/u/app/key": "a key stays as it is",
        "runs": [{"log_tail": {"path": "./run-1.log"}}, 3, None],
        "earlier": "./scrimmage-runs/S",
        "infra": [{"message": "cannot read ~/.config/x: denied"}],
    }


def test_only_a_whole_folder_name_is_shortened() -> None:
    shorten = mcp_server.path_rule(["/home/u/app"], ["/home/u"])
    for text, expected in {
        "/home/u/app": ".",
        "/home/u": "~",
        "'/home/u/app/x' and \"/home/u/app\"": "'./x' and \".\"",
        "at /home/u/app: no, (/home/u/app/a), [/home/u/app]": "at .: no, (./a), [.]",
        "/home/u/app2/x": "~/app2/x",
        "/home/u/app.bak": "~/app.bak",
        "/home/user/x": "/home/user/x",
        "/srv/home/u/app/x": "/srv/home/u/app/x",
        "x/home/u/app": "x/home/u/app",
    }.items():
        assert shorten(text) == expected

    project_is_home = mcp_server.path_rule(["/home/u"], ["/home/u"])
    assert project_is_home("/home/u/x") == "./x"


def test_secrets_are_removed_from_messages_and_a_hash_is_never_changed() -> None:
    secret = "sk-proj-" + "a1B2c3D4e5F6g7H8i9J0"
    looks_like_a_secret = "AKIA" + "0123456789ABCDEF"
    lists = ("mistakes", "notes", "warnings", "infra")
    document = {
        **{name: [{"message": f"the key {secret} leaked"}] for name in lists},
        "rows": [{"test_sha256": looks_like_a_secret}],
    }
    assert mcp_server.forwarded(document, lambda text: text) == {
        **{name: [{"message": "the key [secret removed] leaked"}] for name in lists},
        "rows": [{"test_sha256": looks_like_a_secret}],
    }


def test_the_summary_of_a_test_a_check_and_a_show(project: Project, tmp_path: Path) -> None:
    def run(*arguments: str) -> dict[str, Any]:
        project.capsys.readouterr()
        cli.main([*arguments, "--json"])
        return json.loads(project.capsys.readouterr().out)

    failing, _ = case_result("failing")
    assert mcp_server.summary_lines(failing, {"real": ["tool:check_inventory"]}) == [
        "test: failed (exit 1)",
        "rows: 1 fail, 1 baseline failed",
        "spent $0.0007 of a $5 cap",
        "real: tool:check_inventory",
        f"records: {failing['records']}",
        "messages: mistakes 0, notes 1, warnings 0, infra 0",
    ]

    check = run("check", str(project.toml))
    first_line, *facts, _prices, _messages = mcp_server.summary_lines(check, {})
    assert first_line == "check: ok (exit 0)"
    assert facts == [
        "tests 1, rows 2, runs 6",
        "entry: function acme.agent:answer",
        "cost cap: $5",
        "real: tool:check_inventory",
    ]
    check["summary"].update(budget_usd=None, real=[])
    lines = mcp_server.summary_lines(check, {})
    assert "cost cap: none" in lines
    assert "real: nothing" in lines

    folder, _, _ = write_folder(tmp_path)
    assert mcp_server.summary_lines(run("show", str(folder)), {}) == [
        "show: ok (exit 0)",
        "runs shown: 2",
        "suggestion: rule_on_baseline (a heuristic)",
        "suggestion: crash_after_fault (a heuristic)",
        "messages: mistakes 0, notes 0, warnings 0, infra 0",
    ]


@pytest.mark.parametrize("name", CASES)
def test_the_summary_never_quotes_a_message_or_says_wrong(name: str) -> None:
    document, _ = case_result(name)
    for kind in ("mistakes", "notes", "warnings", "infra"):
        document[kind] = [{"message": "the text of a message"}]
    summary = "\n".join(mcp_server.summary_lines(document, {}))
    assert "the text of a message" not in summary
    assert "wrong" not in summary.lower()


def test_a_stopped_command_gets_10_seconds_more_than_its_runs_to_report() -> None:
    """The server never imports the runner, so it holds its own copy of the limit."""
    assert mcp_server.STOP_GRACE_S == runner.KILL_GRACE_S + 10
