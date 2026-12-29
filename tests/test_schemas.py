"""Tests of the JSON Schemas in the package, and of the plans and records they describe."""

import ast
import dataclasses
import json
import os
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import scrimmage
from config_cases import AGENT, GOOD, MINIMAL, TEST
from conftest import EXAMPLE, doc_pages
from scrimmage import cli, config, decide, plan
from scrimmage.errors import ConfigError

PACKAGE = Path(scrimmage.__file__).parent
SCHEMAS = PACKAGE / "schemas"
TESTS = Path(__file__).parent
DOCS = TESTS.parent / "docs"

GOOD_FILES = {"example": (EXAMPLE / "scrimmage.toml").read_text(), **GOOD}

MODEL_FAULT = {"call": "model", "do": "status 429", "when": "first 3", "model": "gpt-4.1"}
PLAN: dict[str, Any] = {
    "v": 1,
    "run": "run-7f3a9c",
    "test": "order-status",
    "row": "fault 1",
    "mocks": [{"call": "tool:get_order", "returns": "shipped, Oct 30"}],
    "faults": [MODEL_FAULT],
    "tools": ["acme.tools:get_order", "acme.tools:check_inventory"],
    "real": ["tool:check_inventory", "process:g++"],
    "children": False,
    "time_limit_s": 120,
    "model_hosts": [],
    "budget": {"limit_usd": 5.0, "reserve_output_tokens": 4096, "prices": {}},
}
RECORD_LINE: dict[str, Any] = {
    "v": 1,
    "run": "run-17",
    "test": "order-status",
    "row": "fault 1",
    "seq": 2,
    "proc": {"host": "acme-agent-7d9f", "pid": 4121, "started": "2026-11-04T10:00:01Z"},
    "call": "tool:get_order",
    "kind": "tool",
    "action": "fault",
    "fault": {"do": "timeout", "when": "always", "n": 1},
    "args": {"sha256": "9f2c41" + "0" * 58, "bytes": 19, "preview": '{"order_id": "1234"}'},
    "result": None,
    "error": "TimeoutError: get_order timed out",
    "start": "2026-11-04T10:00:03.120Z",
    "ms": 2,
}
MOCK_MISS = {
    "reason": "arguments",
    "seen": '{"sku": "SKU-42"}',
    "method": None,
    "path": None,
    "nearest": {
        "mock": 3,
        "args": '{"sku": "42"}',
        "method": None,
        "path": None,
        "differs": ["sku"],
        "differs_left_out": 0,
    },
}


def schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / f"{name}.v1.json").read_text())


def validator(name: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(schema(name), format_checker=jsonschema.FormatChecker())


def config_errors(text: str) -> list[str]:
    """What the schema finds wrong in a scrimmage.toml."""
    errors = validator("scrimmage-toml").iter_errors(tomllib.loads(text))
    return [error.message for error in errors]


def load_config(folder: Path, text: str) -> config.Config:
    path = folder / "scrimmage.toml"
    path.write_text(text)
    return config.load(path)


def parser_accepts(folder: Path, text: str) -> bool:
    try:
        load_config(folder, text)
    except ConfigError:
        return False
    return True


def refusal_reasons() -> tuple[set[str], set[str]]:
    """The reasons the product code gives for refusing a call, and any that are not plain text."""
    reasons: set[str] = set()
    unread: set[str] = set()
    for path in PACKAGE.glob("*.py"):
        for function in ast.walk(ast.parse(path.read_text())):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            nodes = list(ast.walk(function))
            assigned: dict[str, list[ast.expr]] = {}
            for node in nodes:
                if isinstance(node, ast.Assign):
                    assigned.setdefault(ast.unparse(node.targets[0]), []).append(node.value)
            for node in nodes:
                if not isinstance(node, ast.Call):
                    continue
                if not ast.unparse(node.func).endswith((".refuse", "Decision")):
                    continue
                # A keyword with no name is a ** argument, which could hide a reason.
                keywords = [k.value for k in node.keywords if k.arg in ("reason", None)]
                values = node.args[1:] + keywords
                while values:
                    value = values.pop()
                    if isinstance(value, ast.Constant):
                        reasons.add(str(value.value))
                    elif isinstance(value, ast.IfExp):
                        values += [value.body, value.orelse]
                    elif isinstance(value, ast.Name) and value.id in assigned:
                        values += assigned[value.id]
                    else:
                        unread.add(f"{path.name} {ast.unparse(value)}")
    return reasons, unread


@pytest.mark.parametrize("path", sorted(SCHEMAS.glob("*.json")), ids=lambda path: path.name)
def test_each_schema_is_valid_json_schema(path: Path) -> None:
    jsonschema.Draft202012Validator.check_schema(json.loads(path.read_text()))


def test_scrimmage_schema_prints_the_packaged_schema(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["schema"]) == 0
    assert capsys.readouterr().out == (SCHEMAS / "scrimmage-toml.v1.json").read_text()


def test_every_config_example_in_the_docs_passes_the_parser_and_the_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The examples run "python" and read a token from the environment.
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("TEST_TOKEN", "tt-0123456789abcdef")
    for page in doc_pages(DOCS):
        for example in re.findall(r"```toml\n(.*?)```", page.read_text(), flags=re.S):
            # Most examples show only a part of the file, so try each place the part can go.
            whole_files = [
                example + TEST,
                AGENT + example + TEST,
                example.replace("[agent]\n", AGENT, 1) + TEST,
                f"{MINIMAL}\n{example}",
                f'{MINIMAL}\n[[test.fault]]\ndo = "timeout"\nwhen = "first 1"\n{example}',
            ]
            accepted = [text for text in whole_files if parser_accepts(tmp_path, text)]
            assert accepted, f"{page} has an example the parser rejects\n{example}"
            for text in accepted:
                assert config_errors(text) == [], f"{page}\n{text}"


@pytest.mark.parametrize("name", GOOD_FILES)
def test_the_plan_for_each_good_config_fits_the_schema_and_reads_back_the_same(
    name: str, tmp_path: Path
) -> None:
    settings = load_config(tmp_path, GOOD_FILES[name])
    for row in plan.rows(settings):
        made = dataclasses.replace(plan.plan_for(settings, row, "run-1"), elapsed_s=12.5)
        sent = json.loads(json.dumps(made.to_json()))
        validator("plan").validate(sent)
        assert plan.Plan.from_json(sent).to_json() == sent


@pytest.mark.parametrize(
    "change",
    [
        {"unknown_key": {}},
        {"elapsed_s": -1},
        {"faults": [{"call": "model", "do": "x"}]},
        {"faults": [{**MODEL_FAULT, "model": ""}]},
        {"real": ["process:"]},
        {"real": ["process:a\n"]},
        {"real": ["process:a b"]},
        {"real": ["process:?"]},
    ],
    ids=str,
)
def test_the_plan_schema_rejects_a_bad_plan(change: dict[str, Any]) -> None:
    assert validator("plan").is_valid(PLAN)
    assert not validator("plan").is_valid({**PLAN, **change})


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {**PLAN, "v": 2},
        {**PLAN, "mocks": "x"},
        {**PLAN, "run": 1},
        {**PLAN, "time_limit_s": "soon"},
        {**PLAN, "mocks": [{"call": "tool:a", "returns": 1, "type": 3}]},
    ],
)
def test_the_sdk_rejects_a_bad_plan(bad: object) -> None:
    plan.Plan.from_json(PLAN)
    with pytest.raises(ValueError):
        plan.Plan.from_json(bad)


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"action": "real", "mock_miss": MOCK_MISS},
        {"args_not_plain": True},
        {"call": "process:python3.12"},
        {"call": "process:g++"},
        {"call": "process:?"},
    ],
    ids=str,
)
def test_the_record_schema_accepts_a_good_line(change: dict[str, Any]) -> None:
    validator("record").validate({**RECORD_LINE, **change})


@pytest.mark.parametrize(
    "change",
    [
        {"unknown_key": 1},
        {"call": "process:"},
        {"call": "process:a\n"},
        {"call": "process:a\nb"},
        {"call": "process: "},
        {"call": "process:??"},
    ],
    ids=str,
)
def test_the_record_schema_rejects_a_bad_line(change: dict[str, Any]) -> None:
    assert not validator("record").is_valid({**RECORD_LINE, **change})


def test_the_record_schema_lists_every_reason_for_refusing_a_call() -> None:
    reasons, unread = refusal_reasons()
    # These are the constant added below, and the method every other refusal goes through.
    assert unread == {
        "http_gate.py MISTAKE_REFUSAL",
        "tool_gate.py engine.MISTAKE_REFUSAL",
        "state.py reason",
    }
    listed = schema("record")["$defs"]["call"]["properties"]["reason"]["enum"]
    assert reasons | {decide.MISTAKE_REFUSAL} <= set(listed)


def test_a_record_line_from_0_1_0_with_its_build_still_fits_the_schema() -> None:
    """Version 0.1.0 wrote its git commit into each summary, and later versions do not."""
    line = json.loads((TESTS / "fixtures" / "record_summary_before_build.jsonl").read_text())
    validator("record").validate(line)
    line["summary"]["build"] = {"commit": "0123456789" * 4, "dirty": False, "from": "stamp"}
    validator("record").validate(line)


def test_a_control_field_from_a_later_release_fits_both_schemas() -> None:
    startup_report = json.loads((SCHEMAS / "startup-report.v2.json").read_text())
    control = {
        "reached": True,
        "tls": "none",
        "error": None,
        "detail": None,
        "rtt_ms": 1.0,
        "runner_id": None,
        "url": "http://127.0.0.1:1",
        "from_a_later_release": 1,
    }
    for control_schema in (
        startup_report["$defs"]["control"],
        schema("cli")["$defs"]["test"]["properties"]["control_ping"],
    ):
        jsonschema.Draft202012Validator(control_schema).validate(control)
