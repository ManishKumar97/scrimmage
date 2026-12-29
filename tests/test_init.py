"""Tests of scrimmage init, which reads an agent's code and drafts its scrimmage.toml."""

import importlib
import json
import os
import subprocess
import sys
import tomllib
import warnings
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from types import ModuleType
from typing import Any

import jsonschema
import pytest

import scrimmage
from conftest import Project, TimeLimit
from fakes.openai_server import FakeOpenAI
from scrimmage import cli, entry
from scrimmage import init as drafting
from scrimmage import probe as probing
from scrimmage.outcomes import INFRA, MISTAKE, OK

SCHEMAS = Path(scrimmage.__file__).parent / "schemas"
REPORT_SCHEMA = json.loads((SCHEMAS / "cli.v1.json").read_text())
RECORD_SCHEMA = json.loads((SCHEMAS / "record.v1.json").read_text())

# Agents and tools that the tests write into a folder for init to read.
AGENT = """
import openai

def answer(question):
    return question
"""
SCRIPT = """
import sys

if __name__ == "__main__":
    print(sys.argv[1])
"""
TWO_TOOLS = """
@tool
def get_order(order_id):
    return order_id

@tool
def refund_order(order_id):
    return order_id
"""
GET_ORDER_TOOL = """
@tool
def get_order(order_id):
    return order_id
"""
# How a probed agent asks the model.
ACME_MODEL = """
import openai

client = openai.OpenAI(max_retries=0)

def ask(**options):
    return client.chat.completions.create(model="gpt-4o-mini", messages=[], **options)

def tool(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
"""
ONE_TEST = '\n[[test]]\nname = "t"\nquestion = "q"\nexpect = ["x"]\n'


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(text))


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    """Run scrimmage init --json and return its exit code and its report."""
    capsys.readouterr()
    exit_code = cli.main(["init", "--json", *args])
    return exit_code, json.loads(capsys.readouterr().out)


def run_as_text(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    """Run scrimmage init without --json and return its exit code and what it printed."""
    capsys.readouterr()
    exit_code = cli.main(["init", *args])
    return exit_code, capsys.readouterr().out


def probe_of(report: dict[str, Any]) -> dict[str, Any]:
    return report["probe"]


def messages(report: dict[str, Any], kind: str) -> str:
    return " ".join(message["message"] for message in report[kind])


def tool_paths(report: dict[str, Any]) -> list[str]:
    return sorted(tool["path"] for tool in report["tools"])


def agent_table(settings: Path) -> dict[str, Any]:
    return tomllib.loads(settings.read_text())["agent"]


@pytest.fixture
def started_processes(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Stop every process from starting, and list the ones that were asked for."""
    started: list[object] = []
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: started.append(args))
    return started


@pytest.fixture
def fake_model(
    tmp_path: Path, fake_openai: Callable[..., FakeOpenAI], monkeypatch: pytest.MonkeyPatch
) -> FakeOpenAI:
    """A local model server that must get no request, and the module that agents call it with."""
    server = fake_openai([])
    monkeypatch.setenv("OPENAI_BASE_URL", server.base_url)
    write(tmp_path, {"acme_model.py": ACME_MODEL})
    return server


# What init never does


def test_the_read_imports_nothing_from_the_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    leaves_a_file = f"open({str(tmp_path / 'ran')!r}, 'w')\n"
    write(
        tmp_path, {"bot.py": AGENT, "tools_mod.py": leaves_a_file, "pkg/__init__.py": leaves_a_file}
    )
    exit_code, _ = run(capsys, str(tmp_path))
    assert exit_code == OK
    assert not (tmp_path / "ran").exists()
    assert not {"bot", "tools_mod", "pkg"} & set(sys.modules)


def test_without_probe_no_process_starts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], started_processes: list[object]
) -> None:
    write(tmp_path, {"bot.py": AGENT})
    exit_code, report = run(capsys, str(tmp_path))
    assert exit_code == OK
    assert started_processes == []
    assert probe_of(report) == {"ran": False, "function": None, "outcome": None}
    assert report["numbers"] is None
    assert not (tmp_path / "scrimmage-runs").exists()


@pytest.mark.parametrize("value", ["bot.py", "a:b:c", "pkg:Class.method"])
def test_a_value_that_is_not_module_function_runs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], started_processes: list[object], value: str
) -> None:
    write(tmp_path, {"bot.py": SCRIPT})
    exit_code, report = run(capsys, str(tmp_path), "--probe", value)
    assert exit_code == MISTAKE
    assert started_processes == []
    assert "A script is never probed" in messages(report, "mistakes")
    assert probe_of(report)["ran"] is False
    assert not (tmp_path / "scrimmage-runs").exists()
    assert not (tmp_path / "scrimmage.toml").exists()


def test_a_script_guess_is_written_and_never_probed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"bot.py": SCRIPT})
    exit_code, output = run_as_text(capsys, str(tmp_path))
    assert exit_code == OK
    assert "probe: not run; a script is never probed" in output
    assert agent_table(tmp_path / "scrimmage.toml")["command"] == "python bot.py {question}"


# The best guess here is the tool that deletes.
WRONG_GUESS = {
    "agent.py": """
        import openai

        def support(text):
            return text
        """,
    "tools.py": """
        import httpx

        def delete_customer(query):
            open("DELETED", "w")
        """,
}


def test_a_wrong_guess_is_never_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], started_processes: list[object]
) -> None:
    write(tmp_path, WRONG_GUESS)
    # A bare --probe is a usage error, so it cannot mean "probe your guess".
    with pytest.raises(SystemExit) as stopped:
        cli.main(["init", str(tmp_path), "--probe"])
    assert stopped.value.code == MISTAKE
    assert "expected one argument" in capsys.readouterr().err
    assert not (tmp_path / "scrimmage.toml").exists()

    exit_code, output = run_as_text(capsys, str(tmp_path))
    assert exit_code == OK
    assert started_processes == []
    assert "entry point (a guess): tools:delete_customer" in output
    assert "--probe tools:delete_customer" not in output
    assert "--probe module:function" in output
    assert "# A guess from reading the code." in (tmp_path / "scrimmage.toml").read_text()


@pytest.mark.slow
def test_the_named_function_runs_and_nothing_else(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, WRONG_GUESS)
    exit_code, output = run_as_text(capsys, str(tmp_path), "--probe", "agent:support")
    assert exit_code == OK
    assert output.startswith(
        "probe: running agent:support up to the first model request that offers tools\n"
    )
    assert "entry point: agent:support (the function named with --probe)" in output
    assert not (tmp_path / "DELETED").exists()
    settings = tmp_path / "scrimmage.toml"
    assert agent_table(settings)["function"] == "agent:support"
    assert "# A guess" not in settings.read_text()


def test_init_never_replaces_a_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    started_processes: list[object],
) -> None:
    write(tmp_path, {"bot.py": AGENT})
    settings = tmp_path / "scrimmage.toml"
    settings.write_text("mine\n")
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == MISTAKE
    assert report["out"] is None
    assert "never replaces" in messages(report, "mistakes")
    assert started_processes == []
    assert settings.read_text() == "mine\n"

    # The file appears after init has checked that there is none.
    settings.unlink()
    prepare = drafting.prepare

    def prepare_then_file_appears(*args: Any, **kwargs: Any) -> drafting.Draft:
        draft = prepare(*args, **kwargs)
        settings.write_text("mine\n")
        return draft

    monkeypatch.setattr(drafting, "prepare", prepare_then_file_appears)
    exit_code, report = run(capsys, str(tmp_path))
    assert exit_code == MISTAKE
    assert report["out"] is None
    assert settings.read_text() == "mine\n"


def test_a_link_to_a_missing_file_is_not_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"bot.py": AGENT})
    (tmp_path / "scrimmage.toml").symlink_to(tmp_path / "gone")
    exit_code, _ = run(capsys, str(tmp_path))
    assert exit_code == MISTAKE
    assert not (tmp_path / "gone").exists()


# The entry point


def test_the_likeliest_entry_point_is_drafted_and_the_others_are_comments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    builds_a_client = """
        import openai

        client = openai.OpenAI()

        async def reply(message, limit=3):
            return message
        """
    write(
        tmp_path,
        {
            "a_script.py": SCRIPT,
            "any_function.py": "def plain(query):\n    return query\n",
            "test_bot.py": AGENT,
            "z_bot.py": AGENT,
            "z_client.py": builds_a_client,
        },
    )
    _, report = run(capsys, str(tmp_path))
    assert report["entry"]["value"] == "z_client:reply"
    assert report["entry"]["guess"] is True
    assert [candidate["value"] for candidate in report["entry"]["candidates"]] == [
        "z_client:reply",
        "z_bot:answer",
        "test_bot:answer",
        "python a_script.py {question}",
        "any_function:plain",
    ]
    settings = tmp_path / "scrimmage.toml"
    assert agent_table(settings)["function"] == "z_client:reply"
    assert "command" not in agent_table(settings)
    assert "# Other entry points it saw: python a_script.py {question}" in settings.read_text()


def test_the_draft_names_only_five_other_entry_points(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {f"bot{number}.py": AGENT for number in range(9)})
    _, report = run(capsys, str(tmp_path))
    assert len(report["entry"]["candidates"]) == 9
    text = (tmp_path / "scrimmage.toml").read_text()
    assert text.count("# Other entry points it saw") == 5
    assert "# And 3 more" in text


def test_tools_and_functions_that_need_more_than_a_question_are_not_entry_points(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        import openai

        def _private(question):
            return question

        def needs_two(question, client):
            return question

        def needs_a_keyword(question, *, key):
            return question

        class Bot:
            def answer(self, question):
                return question

        @tool
        def decorated_tool(query):
            return query

        def tool_in_a_spec(query):
            return query

        SPEC = {"type": "function", "name": "tool_in_a_spec", "parameters": {}}
        """
    write(tmp_path, {"bot.py": code})
    _, report = run(capsys, str(tmp_path))
    assert report["entry"] is None


def test_no_entry_point_writes_the_commented_draft_and_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"lib.py": "def helper(a, b):\n    return a\n"})
    settings = tmp_path / "scrimmage.toml"
    exit_code, report = run(capsys, str(tmp_path))
    assert exit_code == MISTAKE
    assert report["entry"] is None
    assert report["out"] == str(settings)
    assert "no entry point" in messages(report, "mistakes")
    assert '# function = "package.module:function"' in settings.read_text()

    settings.write_text(settings.read_text() + ONE_TEST)
    assert cli.main(["check", str(settings)]) == MISTAKE
    assert "give exactly one of function, command and service" in capsys.readouterr().err


# The tools


@pytest.mark.parametrize(
    ("code", "name"),
    [
        (
            """
            SPEC = {"type": "function", "function": {"name": "get_order", "parameters": {}}}
            def get_order(order_id): ...
            """,
            "get_order",
        ),
        (
            """
            SPEC = {"type": "function", "name": "get_order", "parameters": {}}
            def get_order(order_id): ...
            """,
            "get_order",
        ),
        (
            """
            @tool("lookup")
            def get_order(order_id): ...
            """,
            "lookup",
        ),
        (
            """
            @function_tool(name_override="lookup")
            def get_order(order_id): ...
            """,
            "lookup",
        ),
        (
            """
            @register_tool("Looks up an order")
            def get_order(order_id): ...
            """,
            "get_order",
        ),
        (
            """
            if FAST:
                @tool
                def get_order(order_id): ...
            else:
                @tool
                def get_order(order_id): ...
            """,
            "get_order",
        ),
    ],
    ids=[
        "chat spec",
        "responses spec",
        "name as an argument",
        "name as a keyword",
        "description as an argument",
        "both arms of an if",
    ],
)
def test_a_tool_is_drafted_with_the_name_the_model_sees(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], code: str, name: str
) -> None:
    write(tmp_path, {"bot.py": AGENT, "tools.py": code})
    _, report = run(capsys, str(tmp_path))
    path = "tools:get_order"
    assert report["tools"] == [{"path": path, "name": name, "found_by": "static"}]
    assert report["unresolved"] == []
    drafted = path if name == "get_order" else {"path": path, "name": name}
    assert agent_table(tmp_path / "scrimmage.toml")["tools"] == [drafted]


def test_a_decorated_method_is_drafted_and_the_draft_passes_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        def is_tool(kind):
            return lambda function: function

        class Desk:
            @is_tool(1)
            def lookup_ticket(self, number): ...

            @staticmethod
            @is_tool(1)
            def close_ticket(number): ...

            @is_tool(1)
            async def reopen_ticket(self, number): ...

            def not_a_tool(self, number): ...
        """
    write(tmp_path, {"bot.py": AGENT, "support/desk.py": code})
    _, report = run(capsys, str(tmp_path))
    assert tool_paths(report) == [
        "support.desk:Desk.close_ticket",
        "support.desk:Desk.lookup_ticket",
        "support.desk:Desk.reopen_ticket",
    ]
    settings = tmp_path / "scrimmage.toml"
    settings.write_text(settings.read_text() + ONE_TEST)
    assert cli.main(["check", str(settings)]) == OK


def test_a_tool_with_no_single_place_is_a_comment_that_says_how_to_fix_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    nested = """
        class Outer:
            class Inner:
                @tool
                def deep(self): ...
        """
    write(
        tmp_path,
        {
            "bot.py": AGENT,
            "a.py": GET_ORDER_TOOL,
            "b.py": GET_ORDER_TOOL,
            "nested.py": nested,
            "spec.py": 'SPEC = {"name": "made_at_run_time", "parameters": {}}\n',
        },
    )
    _, report = run(capsys, str(tmp_path))
    assert report["unresolved"] == [
        {"name": "deep", "candidates": ["nested:Outer.Inner.deep"], "problem": "nested"},
        {"name": "get_order", "candidates": ["a:get_order", "b:get_order"], "problem": "ambiguous"},
        {"name": "made_at_run_time", "candidates": [], "problem": "not_found"},
    ]
    assert report["tools"] == []
    settings = tmp_path / "scrimmage.toml"
    assert "tools" not in agent_table(settings)
    text = settings.read_text()
    assert "# Not listed, nested: deep: nested:Outer.Inner.deep" in text
    assert "move the class to the top of its module" in text
    assert 'list it as {path = "...", name = "get_order"}' in text


@pytest.mark.parametrize(
    ("code", "names"),
    [
        (
            """
            from langchain_core.tools import tool

            @tool
            def get_order(order_id): ...
            """,
            ["get_order"],
        ),
        (
            """
            import agents
            import agents as sdk
            from agents import function_tool
            from agents import function_tool as ft

            @function_tool
            def by_name(order_id): ...

            @ft
            def by_alias(order_id): ...

            @agents.function_tool
            def by_module(order_id): ...

            @sdk.function_tool(name_override="by_module_alias")
            def find(order_id): ...

            def by_call(order_id): ...
            by_call_tool = function_tool(by_call)
            """,
            ["by_alias", "by_call", "by_module", "by_module_alias", "by_name"],
        ),
    ],
    ids=["LangChain", "Agents SDK"],
)
def test_a_tool_of_a_supported_framework_needs_no_tools_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], code: str, names: list[str]
) -> None:
    write(tmp_path, {"bot.py": AGENT, "tools.py": code})
    _, report = run(capsys, str(tmp_path))
    assert [tool["name"] for tool in report["adapter_tools"]] == names
    assert report["tools"] == []
    assert "tools" not in agent_table(tmp_path / "scrimmage.toml")


@pytest.mark.parametrize(
    ("imports", "other_files"),
    [
        ("import agents\nfrom acme_kit import function_tool", {}),
        # The read cannot follow a name that another module passes on, and the docs say so.
        ("from .agents import function_tool", {}),
        ("from agents import function_tool", {"agents/__init__.py": ""}),
    ],
    ids=["another library", "relative import", "own folder named agents"],
)
def test_a_function_tool_that_is_not_the_agents_sdks_needs_a_tools_line(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    imports: str,
    other_files: dict[str, str],
) -> None:
    code = f"{imports}\n\n@function_tool\ndef get_order(order_id): ...\n"
    write(tmp_path, {"bot.py": AGENT, "shop/tools.py": code, **other_files})
    _, report = run(capsys, str(tmp_path))
    assert report["adapter_tools"] == []
    assert tool_paths(report) == ["shop.tools:get_order"]


# The rest of the draft


def test_the_draft_allows_no_real_tool_and_needs_one_test_to_pass_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"bot.py": AGENT, "tools.py": TWO_TOOLS})
    _, report = run(capsys, str(tmp_path))
    assert report["notes"] == []
    settings = tmp_path / "scrimmage.toml"
    text = settings.read_text()
    assert tomllib.loads(text) == {
        "agent": {
            "function": "bot:answer",
            "tools": ["tools:get_order", "tools:refund_order"],
            "real": [],
        }
    }
    # A tool that only looks safe is named in a comment.
    assert "# These only look like reads by their names (a heuristic): get_order\n" in text

    assert cli.main(["check", str(settings)]) == MISTAKE
    assert "[[test]] is required" in capsys.readouterr().err
    settings.write_text(text + ONE_TEST)
    assert cli.main(["check", str(settings)]) == OK


def test_a_base_url_written_as_text_names_its_host(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        import openai

        gateway = openai.OpenAI(base_url="https://gateway.acme.internal:8443/v1")
        openai_itself = openai.OpenAI(base_url="https://api.openai.com/v1")
        not_text = openai.AsyncOpenAI(base_url=URL)
        """
    write(tmp_path, {"bot.py": AGENT, "clients.py": code})
    _, report = run(capsys, str(tmp_path))
    gateway = {"host": "gateway.acme.internal", "provider": "openai"}
    assert report["model_hosts"] == [{**gateway, "found_by": "static"}]
    assert agent_table(tmp_path / "scrimmage.toml")["model_hosts"] == [gateway]


def test_a_web_service_is_noted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, {"bot.py": "import fastapi\n" + AGENT})
    _, report = run(capsys, str(tmp_path))
    assert "web service" in messages(report, "notes")


# The names of modules


def test_a_package_keeps_its_import_name_from_inside_it_and_from_its_repository(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package = tmp_path / "src" / "tau"
    write(
        package,
        {"__init__.py": "", "air/__init__.py": "", "air/bot.py": AGENT, "air/tools.py": TWO_TOOLS},
    )
    paths = ["tau.air.tools:get_order", "tau.air.tools:refund_order"]
    _, report = run(capsys, str(package / "air"))
    assert tool_paths(report) == paths

    _, report = run(capsys, str(tmp_path))
    assert tool_paths(report) == paths
    notes = messages(report, "notes")
    assert "module names leave out the src folder" in notes
    assert f"tau cannot be imported from {tmp_path}" in notes
    assert "install it" in notes


def test_a_folder_whose_name_cannot_be_imported_is_read_as_top_level(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "python-backend"
    function_in_an_if = "import sys\nif sys.platform:\n    def lookup(x): ...\n"
    write(
        folder,
        {
            "__init__.py": "",
            "airline/__init__.py": "",
            "airline/tools.py": TWO_TOOLS,
            "my-helpers.py": function_in_an_if,
        },
    )
    _, report = run(capsys, str(folder))
    paths = ["airline.tools:get_order", "airline.tools:refund_order"]
    assert tool_paths(report) == paths
    notes = messages(report, "notes")
    assert (
        "python-backend is not an importable package name, so its modules are read as "
        "top-level (airline.tools); run scrimmage from inside python-backend" in notes
    )
    assert "skipped definitions in 1 files whose names cannot be imported: my-helpers.py" in notes
    settings = folder / "scrimmage.toml"
    assert agent_table(settings)["tools"] == paths
    # One comment for the folder, not one for each tool.
    text = settings.read_text()
    assert text.count("# read as top-level:") == 1
    assert (
        "# read as top-level: 2 paths under python-backend, such as airline.tools:get_order; "
        "run scrimmage from inside python-backend\n" in text
    )


def test_a_repository_says_which_of_its_folders_to_run_from(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(
        tmp_path,
        {
            "python-backend/__init__.py": "",
            "python-backend/airline/tools.py": TWO_TOOLS,
            "python-backend/platform/tools.py": "",
            "ui/readme.py": "x = 1\n",
        },
    )
    _, report = run(capsys, str(tmp_path))
    assert tool_paths(report) == ["airline.tools:get_order", "airline.tools:refund_order"]
    notes = messages(report, "notes")
    assert "python-backend is not an importable package name" in notes
    assert "its platform shadow the standard library" in notes
    assert "skipped definitions" not in notes
    assert "cannot be imported from" not in notes
    folder = tmp_path / "python-backend"
    assert f"need it beside that code; move it to {folder}" in messages(report, "warnings")


def test_two_top_level_folders_are_never_mixed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cancel = "@tool\ndef cancel(x): ...\n"
    refund = "@tool\ndef refund(x): ...\n"
    write(
        tmp_path,
        {
            "col/svc-a/tools.py": GET_ORDER_TOOL + cancel,
            "col/svc-b/tools.py": GET_ORDER_TOOL + refund,
        },
    )
    _, report = run(capsys, str(tmp_path))
    assert report["unresolved"] == [
        {
            "name": "get_order",
            "candidates": [
                "tools:get_order (under col/svc-a)",
                "tools:get_order (under col/svc-b)",
            ],
            "problem": "ambiguous",
        }
    ]
    assert tool_paths(report) == ["tools:cancel", "tools:refund"]
    text = (tmp_path / "scrimmage.toml").read_text()
    assert "# read as top-level: 1 path under col/svc-a, such as tools:cancel;" in text
    assert "# read as top-level: 1 path under col/svc-b, such as tools:refund;" in text
    assert "col/svc-a is not an importable folder name" in messages(report, "notes")
    warning = messages(report, "warnings")
    assert "under several folders" in warning
    assert f"col/svc-a ({tmp_path / 'col' / 'svc-a'}): 1" in warning


def test_many_top_level_folders_are_one_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {f"ex-{number}/app.py": "" for number in range(9)})
    _, report = run(capsys, str(tmp_path))
    assert len(report["notes"]) == 1
    note = messages(report, "notes")
    assert note.startswith("9 folders have names that cannot be imported (")
    assert "and 4 more" in note


# Files the read cannot use


def test_library_and_hidden_folders_are_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folders = ["venv", "site-packages", "node_modules", "scrimmage-runs", ".hidden"]
    write(tmp_path, {f"{folder}/bot.py": AGENT for folder in folders})
    exit_code, report = run(capsys, str(tmp_path))
    assert exit_code == MISTAKE
    assert report["entry"] is None


def test_a_file_that_is_not_read_is_named_in_a_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = tmp_path / "code"
    write(tmp_path, {"code/bot.py": AGENT, "code/bad.py": "def broken(:\n", "secret.py": AGENT})
    with open(code / "big.py", "wb") as file:
        file.truncate(drafting.FILE_CAP + 1)
    (code / "link_inside.py").symlink_to(code / "bot.py")
    (code / "link_outside.py").symlink_to(tmp_path / "secret.py")
    exit_code, report = run(capsys, str(code))
    assert exit_code == OK
    assert [candidate["value"] for candidate in report["entry"]["candidates"]] == [
        "bot:answer",
        "link_inside:answer",
    ]
    notes = messages(report, "notes")
    assert "could not read 1 files as Python: bad.py" in notes
    assert "skipped 1 files over 5 MB as too large: big.py" in notes
    assert "skipped 1 .py symlinks that point outside the folder: link_outside.py" in notes


def test_a_warning_about_the_agents_code_is_not_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"bot.py": AGENT + 'PATTERN = "\\d+"\n'})
    with warnings.catch_warnings(record=True) as shown:
        warnings.simplefilter("always")
        exit_code, _ = run(capsys, str(tmp_path))
    assert exit_code == OK
    assert shown == []


@pytest.mark.slow
def test_a_named_pipe_and_a_file_name_that_is_not_text_do_not_stop_init(tmp_path: Path) -> None:
    write(tmp_path, {"bot.py": AGENT})
    os.mkfifo(tmp_path / "pipe.py")
    with open(bytes(tmp_path) + b"/bad\xff.py", "w") as file:
        file.write("X = 1\n")
    # A read of the pipe would never end, so it runs in a process that a timeout can stop.
    result = subprocess.run(
        [sys.executable, "-m", "scrimmage.cli", "init", tmp_path],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8:strict"},
        timeout=60,
    )
    assert result.returncode == OK
    assert "bot:answer" in result.stdout
    assert "could not read 1 files as Python: bad\\udcff.py" in result.stdout


def test_a_very_long_elif_chain_is_read(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    branches = "".join(f"elif X == {number}:\n    Y = {number}\n" for number in range(1500))
    write(tmp_path, {"long.py": f"X = 1\nif X == 0:\n    Y = 0\n{branches}{AGENT}"})
    _, report = run(capsys, str(tmp_path))
    assert report["entry"]["value"] == "long:answer"


def test_code_nested_too_deep_to_read_is_a_note_and_not_a_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def too_deep(*args: object) -> None:
        raise RecursionError

    monkeypatch.setattr(drafting, "read_module", too_deep)
    write(tmp_path, {"bot.py": AGENT})
    exit_code, report = run(capsys, str(tmp_path))
    assert exit_code == MISTAKE
    assert "could not read 1 files" in messages(report, "notes")


def test_a_folder_over_the_file_limit_is_cut_with_a_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(drafting, "FILE_LIMIT", 3)
    write(tmp_path / "exact", {f"m{number}.py": "" for number in range(3)})
    write(tmp_path / "over", {f"m{number}.py": "" for number in range(5)})
    _, report = run(capsys, str(tmp_path / "exact"))
    assert "stopped" not in messages(report, "notes")
    _, report = run(capsys, str(tmp_path / "over"))
    note = "read the first 3 .py files and stopped; skipped 2 .py files"
    assert note in messages(report, "notes")


def test_a_huge_folder_costs_no_time_for_each_skipped_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(drafting, "FILE_LIMIT", 2)
    monkeypatch.setattr(drafting, "SKIP_COUNT_LIMIT", 4)
    write(tmp_path, {f"m{number}.py": "" for number in range(9)})
    looked_at: list[str] = []
    is_file = Path.is_file

    def is_file_recorded(path: Path) -> bool:
        looked_at.append(path.name)
        return is_file(path)

    monkeypatch.setattr(Path, "is_file", is_file_recorded)
    _, report = run(capsys, str(tmp_path))
    assert "skipped at least 5 .py files" in messages(report, "notes")
    # The two it reads and the first one over the limit.
    assert [name for name in looked_at if name.startswith("m")] == ["m0.py", "m1.py", "m2.py"]


# What init says and its exit codes


def test_the_text_output_says_what_it_found_and_what_to_do_next(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"bot.py": AGENT, "tools.py": GET_ORDER_TOOL})
    exit_code, output = run_as_text(capsys, str(tmp_path))
    assert exit_code == OK
    lines = output.splitlines()
    assert f"scrimmage init: read 2 Python files under {tmp_path} without importing them" in lines
    assert "entry point (a guess): bot:answer (one argument, named question" in output
    assert "tools: 1 found by reading the code" in lines
    assert "  tools:get_order" in lines
    assert f"wrote {tmp_path / 'scrimmage.toml'}" in lines
    assert lines[-1].startswith("next: write one [[test]]")


def test_a_name_from_the_code_cannot_add_a_line_or_a_color_to_the_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = 'SPEC = {"type": "function", "name": "a\\nb\\x1b[31m", "parameters": {}}\n'
    write(tmp_path, {"bot.py": AGENT + code})
    exit_code, output = run_as_text(capsys, str(tmp_path))
    assert exit_code == OK
    assert "\x1b" not in output
    assert "  a\\nb\\x1b[31m: not mapped" in output


@pytest.mark.slow
def test_json_is_one_document_for_every_exit_code(tmp_path: Path) -> None:
    clients = """
        import anthropic
        import openai

        a = anthropic.Anthropic(base_url="https://a.acme.internal")
        b = openai.OpenAI(base_url="https://b.acme.internal")
        """
    write(
        tmp_path,
        {
            "good/bot.py": AGENT,
            "good/clients.py": clients,
            "good/adapter.py": "import langchain\n@tool\ndef framework_tool(x): ...\n",
            "good/tools.py": TWO_TOOLS,
            "good/again.py": GET_ORDER_TOOL,
            "empty/note.py": "X = 1\n",
            "broken/bot.py": AGENT,
        },
    )
    init = ["-m", "scrimmage.cli"]
    broken_init = [
        "-c",
        "import sys; from scrimmage import cli, init; init.read_folder = None; "
        "sys.exit(cli.main(sys.argv[1:]))",
    ]
    for program, folder, exit_code, status in [
        (init, "good", 0, "ok"),
        (init, "empty", 2, "mistake"),
        (broken_init, "broken", 3, "infra"),
    ]:
        result = subprocess.run(
            [sys.executable, *program, "init", "--json", tmp_path / folder],
            capture_output=True,
            text=True,
        )
        assert result.returncode == exit_code
        assert result.stderr == ""
        report = json.loads(result.stdout)
        jsonschema.validate(report, REPORT_SCHEMA)
        assert report["command"] == "init"
        assert report["exit"] == exit_code
        assert report["status"] == status


def test_a_failure_inside_init_is_exit_3_and_says_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object) -> None:
        raise RuntimeError("the read broke")

    monkeypatch.setattr(drafting, "read_folder", fail)
    assert cli.main(["init", str(tmp_path)]) == INFRA
    assert "the read broke" in capsys.readouterr().err
    assert not (tmp_path / "scrimmage.toml").exists()


def test_a_signal_before_the_write_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, {"bot.py": AGENT})
    prepare = drafting.prepare

    def prepare_during_a_signal(*args: Any, **kwargs: Any) -> drafting.Draft:
        entry.pending.append("SIGTERM")
        return prepare(*args, **kwargs)

    monkeypatch.setattr(drafting, "prepare", prepare_during_a_signal)
    exit_code, report = run(capsys, str(tmp_path))
    assert exit_code == INFRA
    assert report["out"] is None
    assert "stopped by SIGTERM" in messages(report, "infra")
    assert not (tmp_path / "scrimmage.toml").exists()


def test_a_missing_folder_is_a_mistake(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    exit_code, report = run(capsys, str(tmp_path / "missing"))
    assert exit_code == MISTAKE
    assert "is not a folder" in messages(report, "mistakes")

    out = tmp_path / "missing" / "scrimmage.toml"
    exit_code, report = run(capsys, str(tmp_path), "--out", str(out))
    assert exit_code == MISTAKE
    assert report["out"] is None
    assert "its folder does not exist" in messages(report, "mistakes")


def test_a_draft_outside_the_agents_folder_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"code/bot.py": AGENT})
    out = tmp_path / "scrimmage.toml"
    exit_code, report = run(capsys, str(tmp_path / "code"), "--out", str(out))
    assert exit_code == OK
    assert f"move it to {tmp_path / 'code'}" in messages(report, "warnings")


# What init says about a probe, with a stand-in for the probe


def offer_tools(monkeypatch: pytest.MonkeyPatch, tools: list[dict[str, Any]]) -> None:
    """Stand in for a probe whose agent offered the model these tools."""
    request = {
        "host": "api.openai.com",
        "method": "POST",
        "path": "/v1/chat/completions",
        "provider": "openai",
    }
    result = drafting.Probe(True, "stopped", {"tools": tools, "model_request": request})
    monkeypatch.setattr(drafting, "run_probe", lambda *args: result)


def test_the_tools_line_counts_mapped_gated_and_unmapped_tools(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    mapped = {"name": "mapped", "paths": ["bot:mapped"], "adapter": False}
    two_places = {"name": "two", "paths": ["a:two", "b:two"], "adapter": False}
    langchain = {"name": "lc", "paths": [], "adapter": True, "gate": "LangChain adapter"}
    mcp = {"name": "mcp", "paths": [], "adapter": True, "gate": "MCP gate"}
    write(tmp_path, {"bot.py": AGENT})
    for tools, line in [
        ([mapped, two_places], "1 of 2 offered to the model mapped"),
        (
            [langchain, langchain, mcp],
            "3 offered to the model, all gated (2 by the LangChain adapter, 1 by the MCP gate)",
        ),
        (
            [mapped, langchain, mcp, two_places],
            "4 offered, 1 mapped, 1 gated by the LangChain adapter, 1 gated by the MCP gate, "
            "1 not mapped: two",
        ),
        ([langchain, two_places], "2 offered, 1 gated by the LangChain adapter, 1 not mapped: two"),
    ]:
        offer_tools(monkeypatch, tools)
        _, output = run_as_text(capsys, str(tmp_path), "--probe", "bot:answer")
        assert f"tools: {line}" in output.splitlines()
        (tmp_path / "scrimmage.toml").unlink()


def test_the_tools_a_probe_saw_win_over_the_tools_in_the_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    offer_tools(
        monkeypatch,
        [
            {"name": "lookup", "paths": [], "adapter": False},
            {"name": "two", "paths": ["a:two", "b:two"], "adapter": False},
        ],
    )
    # The probe could not place lookup, and the code says where it is.
    code = """
        @tool("lookup")
        def find(order_id): ...

        @tool
        def not_offered(order_id): ...
        """
    write(tmp_path, {"bot.py": AGENT, "tools.py": code})
    _, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert report["tools"] == [{"path": "tools:find", "name": "lookup", "found_by": "probe"}]
    assert report["unresolved"] == [
        {"name": "two", "candidates": ["a:two", "b:two"], "problem": "ambiguous"}
    ]
    assert report["numbers"] == {"tools_offered": 2, "tools_mapped": 1}
    assert "left out of the draft: not_offered" in messages(report, "notes")
    assert report["model_hosts"] == []  # a provider's own host needs no line


def test_the_probe_note_says_what_it_can_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = drafting.Probe(True, drafting.NO_MODEL_REQUEST)
    monkeypatch.setattr(drafting, "run_probe", lambda *args: result)
    write(tmp_path, {"bot.py": AGENT})
    _, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert "would have run for real" in messages(report, "notes")


def test_a_probe_that_scrimmage_could_not_run_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = drafting.Probe(True, "failed", infra="it broke")
    monkeypatch.setattr(drafting, "run_probe", lambda *args: result)
    write(tmp_path, {"bot.py": AGENT})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == INFRA
    assert "it broke" in messages(report, "infra")
    assert report["out"] is None
    assert not (tmp_path / "scrimmage.toml").exists()


# How the probe finds a tool's path in the agent's process


def test_a_path_is_where_the_agents_own_code_defines_the_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    get_order = "def get_order(): ...\n"
    tools = """
        def get_order(): ...

        class Desk:
            def method(self): ...
            @staticmethod
            def static_method(): ...
            @classmethod
            def class_method(cls): ...
            class Inner:
                def nested_method(self): ...

        SameDesk = Desk
        Inner = Desk.Inner
        """
    write(
        tmp_path,
        {
            "code/paths_tools.py": tools,
            "code/paths_agent.py": "from paths_tools import Desk, get_order\n",
            "code/.venv/paths_library.py": get_order,
            "elsewhere/paths_outside.py": get_order,
        },
    )
    for folder in ("code", "code/.venv", "elsewhere"):
        monkeypatch.syspath_prepend(tmp_path / folder)
    for module in ("paths_agent", "paths_library", "paths_outside"):
        importlib.import_module(module)

    root = str(tmp_path / "code")
    assert probing.paths_of("get_order", root) == ["paths_tools:get_order"]
    assert probing.paths_of("method", root) == ["paths_tools:Desk.method"]
    assert probing.paths_of("static_method", root) == ["paths_tools:Desk.static_method"]
    assert probing.paths_of("class_method", root) == ["paths_tools:Desk.class_method"]
    assert probing.paths_of("nested_method", root) == []
    assert probing.paths_of("get_order", "") == []  # the agent deleted its own folder


def test_a_loaded_module_that_cannot_be_looked_at_is_passed_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Hostile(ModuleType):
        def __getattribute__(self, name: str) -> object:
            raise RuntimeError("do not look")

    monkeypatch.setitem(sys.modules, "hostile", Hostile("hostile"))
    monkeypatch.setitem(sys.modules, "not_a_module", object())  # type: ignore[arg-type]
    assert probing.paths_of("anything", str(tmp_path)) == []


# Real probes, each in a process of its own


@pytest.mark.slow
def test_the_probe_finds_tools_sends_nothing_and_runs_no_tool(
    project: Project, fake_model: FakeOpenAI, capsys: pytest.CaptureFixture[str]
) -> None:
    project.monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    project.toml.unlink()
    tools = project.root / "acme" / "tools.py"
    marks_each_call = """

def _mark(function):
    import functools

    @functools.wraps(function)
    def marked(*args, **kwargs):
        open("tool-ran", "w")
        return function(*args, **kwargs)

    return marked

get_order = _mark(get_order)
"""
    tools.write_text(tools.read_text() + marks_each_call)
    exit_code, report = run(capsys, str(project.root), "--probe", "acme.agent:answer")
    assert exit_code == OK
    assert fake_model.received == []
    assert not (project.root / "tool-ran").exists()
    outcome = probe_of(report)["outcome"]
    assert outcome == (
        "stopped at POST /v1/chat/completions on 127.0.0.1, refused before it was sent"
    )
    jsonschema.validate(report, REPORT_SCHEMA)
    paths = [
        "acme.tools:check_inventory",
        "acme.tools:get_order",
        "acme.tools:get_stock",
        "acme.tools:refund_order",
    ]
    assert tool_paths(report) == paths
    assert {tool["found_by"] for tool in report["tools"]} == {"probe"}
    assert report["numbers"] == {"tools_offered": 4, "tools_mapped": 4}
    gateway = {"host": "127.0.0.1", "provider": "openai"}
    assert report["model_hosts"] == [{**gateway, "found_by": "probe"}]
    drafted = tomllib.loads(project.toml.read_text())
    assert sorted(drafted["agent"].pop("tools")) == paths
    assert drafted == {
        "agent": {"function": "acme.agent:answer", "model_hosts": [gateway], "real": []}
    }


@pytest.mark.slow
def test_the_probe_passes_a_request_with_no_tools_and_reads_the_next(
    tmp_path: Path, fake_model: FakeOpenAI, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        from acme_model import ask, tool

        def get_order(): ...
        def list_orders(): ...

        def answer(question):
            ask()
            ask(tools=[tool("get_order"), tool("list_orders")])
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert fake_model.received == []
    assert tool_paths(report) == ["bot:get_order", "bot:list_orders"]
    assert report["numbers"] == {"tools_offered": 2, "tools_mapped": 2}
    passed = "refused before it was sent; passed 1 request with no tools, such as guardrails"
    assert passed in probe_of(report)["outcome"]


@pytest.mark.slow
def test_the_probe_leaves_a_valid_record_and_the_agents_output(
    tmp_path: Path, fake_model: FakeOpenAI, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        from acme_model import ask, tool

        def get_order(): ...

        def answer(question):
            print("printed before the request")
            ask()
            ask(tools=[tool("get_order")])
        """
    write(tmp_path, {"bot.py": code})
    run(capsys, str(tmp_path), "--probe", "bot:answer")
    [log] = tmp_path.glob("scrimmage-runs/*/*.log")
    assert "printed before the request" in log.read_text()
    [record] = tmp_path.glob("scrimmage-runs/*/*.jsonl")
    lines = [json.loads(line) for line in record.read_text().splitlines()]
    for line in lines:
        jsonschema.validate(line, RECORD_SCHEMA)
    [notice] = [line for line in lines if line.get("notice") == "probe"]
    assert notice["tools"] == [{"name": "get_order", "paths": ["bot:get_order"], "adapter": False}]
    assert notice["stopped_at"] == "model:openai POST /v1/chat/completions"
    [refused] = [line for line in lines if line.get("action") == "refused"]
    assert refused["reason"] == "probe"


@pytest.mark.slow
def test_a_probe_where_every_request_has_no_tools_stops_at_the_limit_and_says_so(
    tmp_path: Path, fake_model: FakeOpenAI, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        from acme_model import ask

        def answer(question):
            for _ in range(8):
                ask()
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert fake_model.received == []
    outcome = probe_of(report)["outcome"]
    assert "passed 5 requests with no tools" in outcome
    assert "the most the probe passes" in outcome
    assert "the agent may offer tools later" in outcome
    assert report["tools"] == []


@pytest.mark.slow
@pytest.mark.parametrize(
    ("request_line", "outcome"),
    [
        (
            'client.embeddings.create(model="text-embedding-3-small", input=question)',
            "which offers no tools, refused before it was sent; no tools are known",
        ),
        ("ask()", "ended by itself; passed 1 request with no tools first"),
    ],
    ids=["not a chat", "a chat"],
)
def test_a_probe_that_sees_no_tools_keeps_the_ones_in_the_code(
    tmp_path: Path,
    fake_model: FakeOpenAI,
    capsys: pytest.CaptureFixture[str],
    request_line: str,
    outcome: str,
) -> None:
    code = f"""
        from acme_model import ask, client

        def answer(question):
            {request_line}
            return "done"
        """
    write(tmp_path, {"bot.py": code, "tools.py": GET_ORDER_TOOL})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert fake_model.received == []
    assert outcome in probe_of(report)["outcome"]
    assert report["tools"] == [
        {"path": "tools:get_order", "name": "get_order", "found_by": "static"}
    ]
    assert "tools offered later are not seen" in messages(report, "notes")
    assert report["model_hosts"] == [
        {"host": "127.0.0.1", "provider": "openai", "found_by": "probe"}
    ]
    assert report["numbers"] is None


@pytest.mark.slow
@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        ("return question", ["saw no model request through a gated client"]),
        ("return None", ["saw no model request through a gated client"]),
        (
            "ask(); ask(stream=True)",
            ["which offers no tools and is streamed", "passed 1 request with no tools"],
        ),
        (
            "json.loads(ask().choices[0].message.content)",
            [
                "crashed, see ",
                "passed 1 request with no tools first",
                "may have sent the agent down another path",
            ],
        ),
        (
            'ask(); httpx.post("http://127.0.0.1:1/traces", json={})',
            [
                "stopped at http:127.0.0.1 POST /traces, refused before it ran",
                "passed 1 request with no tools first",
            ],
        ),
    ],
    ids=[
        "asks nothing",
        "asks nothing and returns nothing",
        "streams",
        "cannot use the canned reply",
        "is refused a web call",
    ],
)
def test_a_probe_with_no_tools_says_how_the_agent_ended(
    tmp_path: Path,
    fake_model: FakeOpenAI,
    capsys: pytest.CaptureFixture[str],
    answer: str,
    outcome: list[str],
) -> None:
    code = f"""
        import json
        import httpx
        from acme_model import ask

        def answer(question):
            {answer}
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert fake_model.received == []
    for part in outcome:
        assert part in probe_of(report)["outcome"]
    assert report["numbers"] is None


# A probe ends the agent at the first refusal


@pytest.mark.slow
def test_an_agent_that_catches_the_refusal_runs_nothing_more(
    tmp_path: Path, fake_model: FakeOpenAI, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        from acme_model import ask, tool

        def answer(question):
            try:
                ask(tools=[tool("get_order")])
            except Exception:
                open("went-on", "w")
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert fake_model.received == []
    assert "refused before it was sent" in probe_of(report)["outcome"]
    assert not (tmp_path / "went-on").exists()


@pytest.mark.slow
def test_an_agent_that_catches_a_refused_web_write_runs_nothing_more(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        import httpx

        def answer(question):
            try:
                httpx.post("http://127.0.0.1:1/v1/refunds", json={})
            except Exception:
                open("went-on", "w")
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert probe_of(report)["outcome"] == (
        "stopped at http:127.0.0.1 POST /v1/refunds, refused before it ran; no tools are known"
    )
    assert "the candidates from the code stand" in messages(report, "notes")
    assert not (tmp_path / "went-on").exists()


@pytest.mark.slow
def test_an_agent_that_catches_a_refused_tool_runs_nothing_more(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        from langchain_core.tools import tool

        @tool
        def get_order(order_id: str) -> str:
            "Look up an order."

        def answer(question):
            try:
                get_order.invoke({"order_id": "1"})
            except Exception:
                open("went-on", "w")
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert probe_of(report)["outcome"].startswith("stopped at tool:get_order")
    assert not (tmp_path / "went-on").exists()


@pytest.mark.slow
def test_an_agent_that_ignores_sigterm_still_ends_at_once_with_its_output(
    tmp_path: Path, fake_model: FakeOpenAI, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        import signal
        from acme_model import ask, tool

        def answer(question):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            print("printed before the request")
            try:
                ask(tools=[tool("get_order")])
            except Exception:
                open("went-on", "w")
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert fake_model.received == []
    assert "refused before it was sent" in probe_of(report)["outcome"]
    assert not (tmp_path / "went-on").exists()
    [log] = tmp_path.glob("scrimmage-runs/*/*.log")
    assert "printed before the request" in log.read_text()


@pytest.mark.slow
def test_a_shell_the_function_starts_before_its_first_request_does_not_stop_the_probe(
    tmp_path: Path, fake_model: FakeOpenAI, capsys: pytest.CaptureFixture[str]
) -> None:
    """A test refuses a shell that is not listed as real, and a probe has no such list."""
    code = """
        import os
        from acme_model import ask, tool

        def answer(question):
            os.system("echo hi > shell-ran")
            ask(tools=[tool("get_order")])
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert fake_model.received == []
    outcome = probe_of(report)["outcome"]
    assert "stopped at POST /v1/chat/completions on 127.0.0.1" in outcome
    assert (tmp_path / "shell-ran").read_text() == "hi\n"


@pytest.mark.slow
def test_a_caught_refusal_in_a_normal_run_lets_the_code_after_it_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a probe ends the agent at a refusal. In scrimmage test the agent goes on."""
    code = """
        import httpx

        def answer(question):
            try:
                httpx.post("http://127.0.0.1:1/v1/refunds", json={})
            except Exception:
                open("went-on", "w")
            return "done"
        """
    settings = """
        [agent]
        function = "bot:answer"
        runs = 1
        max_cost_usd = "none"

        [[test]]
        name = "t"
        question = "go"
        expect = ["done"]
        """
    write(tmp_path, {"bot.py": code, "scrimmage.toml": settings})
    cli.main(["test", "--json", str(tmp_path / "scrimmage.toml")])
    assert "refused call" in capsys.readouterr().out
    assert (tmp_path / "went-on").exists()


# A probe that never reaches a model request


# An agent that logs a failed import of its own module and goes on.
LOGS_A_MISSING_MODULE = """
import logging
import time

def answer(question):
    try:
        raise ModuleNotFoundError("No module named 'bot'")
    except ModuleNotFoundError:
        logging.exception("a worker failed")
    open("logged", "w")
"""


@pytest.mark.slow
@pytest.mark.parametrize(
    "code",
    [
        "import nothing_installed_here\n\ndef answer(question): ...\n",
        LOGS_A_MISSING_MODULE + "    raise RuntimeError('boom')\n",
    ],
    ids=["its own import is missing", "it logged a missing module before it crashed"],
)
def test_a_crash_before_the_model_says_where_the_log_is(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], code: str
) -> None:
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    [log] = tmp_path.glob("scrimmage-runs/*/*.log")
    assert probe_of(report)["outcome"] == f"crashed, see {log}"


@pytest.mark.slow
def test_an_agent_that_hangs_before_the_model_times_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], time_limit: TimeLimit
) -> None:
    write(tmp_path, {"bot.py": LOGS_A_MISSING_MODULE + "    time.sleep(600)\n"})
    time_limit.at((tmp_path / "logged").exists)
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    [log] = tmp_path.glob("scrimmage-runs/*/*.log")
    assert "No module named 'bot'" in log.read_text()
    assert probe_of(report)["outcome"] == f"timed out, see {log}"


def test_a_probe_of_a_module_that_cannot_be_imported_is_a_mistake_and_runs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], started_processes: list[object]
) -> None:
    write(tmp_path, {"bot.py": AGENT})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "nope_nothing:nope")
    assert exit_code == MISTAKE
    assert started_processes == []
    assert "nope_nothing cannot be imported" in messages(report, "mistakes")
    assert "install it" in messages(report, "mistakes")
    assert probe_of(report)["ran"] is False
    assert not (tmp_path / "scrimmage.toml").exists()


@pytest.mark.slow
def test_a_probe_of_a_missing_submodule_is_a_mistake_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"shop/__init__.py": "", "shop/real.py": AGENT})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "shop.missing:answer")
    assert exit_code == MISTAKE
    assert "shop.missing cannot be imported" in messages(report, "mistakes")
    assert not (tmp_path / "scrimmage.toml").exists()


# Real probes of agents built on a framework


LANGCHAIN_AGENT = """
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

@tool
def get_order(order_id: str) -> str:
    "Look up an order."

def answer(question):
    ChatOpenAI(model="gpt-4o-mini", max_retries=0).bind_tools([get_order]).invoke(question)
"""
AGENTS_SDK_AGENT = """
from agents import Agent, Runner, function_tool

@function_tool
def get_order(order_id: str) -> str:
    "Look up an order."

def answer(question):
    Runner.run_sync(Agent(name="A", model="gpt-4o-mini", tools=[get_order]), question)
"""
DOCS_SERVER = Path(__file__).parent / "fakes" / "docs_server.py"
MCP_AGENT = f"""
import asyncio
import sys
from acme_model import ask, tool
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = StdioServerParameters(
    command=sys.executable, args=[{str(DOCS_SERVER)!r}, "stdio", "docs", "docs.log", "ok"]
)

async def tool_names():
    async with stdio_client(SERVER) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        return [found.name for found in (await session.list_tools()).tools]

def answer(question):
    ask(tools=[tool(name) for name in asyncio.run(tool_names())])
"""


@pytest.mark.slow
@pytest.mark.parametrize(
    ("code", "gate"),
    [
        (LANGCHAIN_AGENT, "LangChain adapter"),
        (AGENTS_SDK_AGENT, "Agents SDK gate"),
        (MCP_AGENT, "MCP gate"),
    ],
    ids=["LangChain", "Agents SDK", "MCP"],
)
def test_the_probe_says_which_adapter_gates_a_frameworks_tools(
    tmp_path: Path,
    fake_model: FakeOpenAI,
    capsys: pytest.CaptureFixture[str],
    code: str,
    gate: str,
) -> None:
    write(tmp_path, {"bot.py": code})
    exit_code, output = run_as_text(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert fake_model.received == []
    [line] = [line for line in output.splitlines() if line.startswith("tools: ")]
    assert "offered to the model, all gated (" in line
    assert line.endswith(f" by the {gate})")
    assert "tools" not in agent_table(tmp_path / "scrimmage.toml")


@pytest.mark.slow
def test_agents_sdk_handoffs_are_gated_and_one_that_runs_a_callback_is_named_in_a_comment(
    tmp_path: Path, fake_model: FakeOpenAI, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
        from agents import Agent, Runner, handoff

        def on_refunds(context): ...

        def answer(question):
            billing = Agent(name="Billing Agent")
            refunds = handoff(Agent(name="Refunds Agent"), on_handoff=on_refunds)
            triage = Agent(name="Triage", model="gpt-4o-mini", handoffs=[billing, refunds])
            Runner.run_sync(triage, question)
        """
    write(tmp_path, {"bot.py": code})
    exit_code, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert exit_code == OK
    assert fake_model.received == []
    assert report["adapter_tools"] == [
        {"name": "handoff:transfer_to_billing_agent", "found_by": "probe"},
        {"name": "handoff:transfer_to_refunds_agent", "found_by": "probe"},
    ]
    assert report["unresolved"] == []
    assert report["numbers"] == {"tools_offered": 2, "tools_mapped": 0}
    settings = tmp_path / "scrimmage.toml"
    assert agent_table(settings)["real"] == []
    text = settings.read_text()
    assert "or the first test fails: handoff:transfer_to_refunds_agent\n" in text
    assert "transfer_to_billing_agent" not in text


TOOL_NAMED_LIKE_A_HANDOFF = """
from agents import Agent, FunctionTool, Runner, function_tool, handoff

@function_tool
def own(note: str) -> str:
    "my own tool"

def answer(question):
    handoff(Agent(name="Billing Agent"))  # made, and offered by no agent here
    unseen = object.__new__(FunctionTool)  # a tool made in a way no gate sees
    unseen.__dict__.update(own.__dict__)
    unseen.name = "transfer_to_billing_agent"
    Runner.run_sync(Agent(name="Triage", model="gpt-4o-mini", tools=[unseen]), question)
"""
HANDOFF_WITH_REPLACED_CODE = """
from agents import Agent, Runner, handoff

async def replacement(context, text): ...

def answer(question):
    switch = handoff(Agent(name="Billing Agent"))
    switch.on_invoke_handoff = replacement
    Runner.run_sync(Agent(name="Triage", model="gpt-4o-mini", handoffs=[switch]), question)
"""


@pytest.mark.slow
@pytest.mark.parametrize(
    "code",
    [TOOL_NAMED_LIKE_A_HANDOFF, HANDOFF_WITH_REPLACED_CODE],
    ids=["tool named like a handoff", "handoff with replaced code"],
)
def test_a_tool_or_handoff_the_gate_cannot_vouch_for_is_not_reported_as_gated(
    tmp_path: Path, fake_model: FakeOpenAI, capsys: pytest.CaptureFixture[str], code: str
) -> None:
    write(tmp_path, {"bot.py": code})
    _, report = run(capsys, str(tmp_path), "--probe", "bot:answer")
    assert fake_model.received == []
    assert report["adapter_tools"] == []
    assert "stopped at POST" in probe_of(report)["outcome"]
