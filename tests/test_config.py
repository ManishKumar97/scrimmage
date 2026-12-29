"""Tests of config.py, which reads scrimmage.toml and turns it into the settings of a test."""

import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import config_cases
from scrimmage import config, plan, runner, validate
from scrimmage.config import Fault, Mock
from scrimmage.errors import ConfigError
from scrimmage.provider_openai import Rates

SCHEMAS = Path(config.__file__).parent / "schemas"
TOOLS = (
    'tools = ["acme.tools:get_order", "acme.tools:check_inventory", "acme.tools:refund_order"]\n'
)
MOCK_ALL = '\n[[test.mock]]\ncall = "{}"\nreturns = 1\n'
MOCK_ONE = '\n[[test.mock]]\ncall = "{}"\nreturns = 2\nargs = {{a = 1}}\n'


def load(tmp_path: Path, text: str) -> config.Config:
    path = tmp_path / "scrimmage.toml"
    path.write_text(text)
    return config.load(path)


def mistakes_in(tmp_path: Path, text: str) -> list[str]:
    """Load a bad file and return the messages of its error."""
    with pytest.raises(ConfigError) as error:
        load(tmp_path, text)
    return list(error.value.problems)


def messages_of(schema: object) -> set[str]:
    """Every errorMessage in the schema and in all its parts."""
    if isinstance(schema, list):
        return {message for part in schema for message in messages_of(part)}
    if not isinstance(schema, dict):
        return set()
    own = {schema["errorMessage"]} if isinstance(schema.get("errorMessage"), str) else set()
    return own.union(*(messages_of(part) for part in schema.values()))


def schema_errors(schema: str, document: Any) -> list[str]:
    rules = json.loads((SCHEMAS / schema).read_text())
    return [error.message for error in jsonschema.Draft202012Validator(rules).iter_errors(document)]


# Bad files


def marked_wrong(text: str) -> list[str]:
    """What the "# wrong" marks of a bad file say must be in its messages."""
    words: list[str] = []
    for line in text.splitlines():
        code, mark, word = line.partition("# wrong")
        if mark:
            words.append(word.strip() or code.split("=")[0].strip())
    return words


@pytest.mark.parametrize("name", config_cases.BAD)
def test_each_wrong_line_gives_one_message(tmp_path: Path, name: str) -> None:
    text = config_cases.BAD[name]
    messages = mistakes_in(tmp_path, text)
    words = marked_wrong(text)
    assert [word for word in words if word not in "\n".join(messages)] == []
    assert len(messages) == len(words), messages


def test_the_bad_files_cover_every_error_message_of_the_schema(tmp_path: Path) -> None:
    told = [
        message for text in config_cases.BAD.values() for message in mistakes_in(tmp_path, text)
    ]
    printed = "\n".join(told)
    assert {m for m in messages_of(validate.load_schema()) if m not in printed} == set()


# Mistakes that would let a real call out, or spend without a budget


@pytest.mark.parametrize("key", ["command", "start"])
@pytest.mark.parametrize(
    ("flags", "named"), [("-I", "-I"), ("-S", "-S"), ("-E", "-E"), ("-W ignore -S", "-S")]
)
def test_a_flag_that_skips_scrimmage_is_refused(
    tmp_path: Path, key: str, flags: str, named: str
) -> None:
    text = config_cases.SCRIPT if key == "command" else config_cases.MANAGED
    assert mistakes_in(tmp_path, text.replace("python3", f"{sys.executable} {flags}")) == [
        f"[agent] {key}: remove {named}. With it, Python would start without Scrimmage, so every "
        "call would be real"
    ]


@pytest.mark.parametrize(
    ("entry", "provider"),
    [
        ("http:guard.internal POST /v1/chat/completions", "openai"),
        ("http:guard.internal POST /v1/messages", "anthropic"),
    ],
)
def test_real_cannot_list_a_model_path_as_a_web_request(
    tmp_path: Path, entry: str, provider: str
) -> None:
    text = config_cases.agent(f'real = ["{entry}"]\n')
    [message] = mistakes_in(tmp_path, text)
    assert "is a model call, and no budget would cover it" in message
    assert f'{{host = "guard.internal", provider = "{provider}"}}' in message
    # Another path, or the host and method alone, is the team's to list.
    for allowed in ("http:guard.internal POST /v1/refunds", "http:guard.internal POST"):
        assert load(tmp_path, text.replace(entry, allowed)).agent.real == (allowed,)


@pytest.mark.parametrize(
    ("control", "message"),
    [
        ("172.17.0.1:8766", "is not on this machine, so records would cross the network in clear"),
        ("0.0.0.0:8766", "must be one IP address of this machine and a port"),
        ("localhost:8766", "must be one IP address of this machine and a port"),
        ("127.0.0.1:70000", "must be one IP address of this machine and a port"),
    ],
)
def test_the_control_address_must_be_safe(tmp_path: Path, control: str, message: str) -> None:
    text = config_cases.SERVICE.replace("[agent]\n", f'[agent]\ncontrol = "{control}"\n')
    [problem] = mistakes_in(tmp_path, text)
    assert problem.startswith(f"[agent] control: {control!r} {message}")


def test_control_may_leave_this_machine_only_with_a_certificate(tmp_path: Path) -> None:
    settings = 'control = "172.17.0.1:8766"\ncontrol_tls = {cert = "a.pem", key = "a.key"}\n'
    agent = load(tmp_path, config_cases.SERVICE.replace("[agent]\n", f"[agent]\n{settings}")).agent
    assert (agent.control, agent.control_tls) == ("172.17.0.1:8766", ("a.pem", "a.key"))


# [agent]


def test_every_agent_setting_is_read(tmp_path: Path) -> None:
    assert load(tmp_path, config_cases.EVERY_KEY).agent == config.Agent(
        function="acme.agent:answer",
        children=True,
        runs=2,
        parallel=2,
        run_timeout=30.5,
        tools=("acme.tools:get_order", "acme.toolkit:StoreTools.get_stock"),
        renames=(("acme.toolkit:StoreTools.get_stock", "stock-level"),),
        real=(
            "tool:get_order",
            "tool:*",
            "http:inventory.acme.internal",
            "http:pay.acme.internal POST",
            "http:inventory.acme.internal GET /stock",
            "http:fd00::1",
            "mcp:docs/search",
            "hosted:mcp/docs",
            "process:python",
        ),
        max_cost_usd=0.5,
        model_hosts=(config.ModelHost("gateway.acme.internal", "openai"),),
        reserve_output_tokens=512,
        answer="messages[-1].content",
        prices=(("gpt-4o-mini", Rates(0.15, 0.6, 0.075)), ("", Rates(2.0, 8.0))),
    )


def test_defaults(tmp_path: Path) -> None:
    agent = load(tmp_path, config_cases.MINIMAL).agent
    assert (agent.runs, agent.parallel, agent.run_timeout) == (3, 4, 120.0)
    # None means not said. An empty writes says the agent has none.
    assert (agent.writes, agent.reads) == (None, None)


def test_the_model_settings_and_their_defaults(tmp_path: Path) -> None:
    default = load(tmp_path, config_cases.MINIMAL).agent
    assert (default.max_cost_usd, default.reserve_output_tokens) == (5.0, 4096)
    settings = "max_cost_usd = 2.5\nreserve_output_tokens = 100\n"
    agent = load(tmp_path, config_cases.agent(settings)).agent
    assert (agent.max_cost_usd, agent.reserve_output_tokens) == (2.5, 100)


def test_the_budget_turns_off_only_on_purpose(tmp_path: Path) -> None:
    agent = load(tmp_path, config_cases.agent('max_cost_usd = "none"\n')).agent
    assert agent.max_cost_usd is None


def test_prices_and_model_hosts_are_read(tmp_path: Path) -> None:
    settings = (
        'model_hosts = [{host = "gateway.acme.internal", provider = "openai"}]\n'
        "prices = {acme-llama = {input = 0.6, output = 0.7}}\n"
    )
    agent = load(tmp_path, config_cases.agent(settings)).agent
    assert agent.prices == (("acme-llama", Rates(0.6, 0.7)),)
    assert agent.model_hosts == (config.ModelHost("gateway.acme.internal", "openai"),)


def test_the_output_limits_reach_the_agents_process(tmp_path: Path) -> None:
    settings = "max_reply_tokens = 2048\nhold_output_tokens = 8192\n"
    cfg = load(tmp_path, config_cases.agent(settings))
    sent = plan.plan_for(cfg, plan.rows(cfg)[0], "run-1")
    received = plan.Plan.from_json(json.loads(json.dumps(sent.to_json())))
    assert (received.max_reply_tokens, received.hold_output_tokens) == (2048, 8192)


def test_a_test_becomes_a_baseline_row_and_one_row_per_fault(tmp_path: Path) -> None:
    fault = '\n[[test.fault]]\ncall = "tool:t"\ndo = "timeout"\nwhen = "first 1"\n'
    cfg = load(tmp_path, config_cases.MINIMAL + MOCK_ALL.format("tool:t") + fault)
    rows = plan.rows(cfg)
    assert [(row.name, row.fault) for row in rows] == [
        ("baseline", None),
        ("fault 1", Fault("tool:t", "timeout", "first 1")),
    ]
    baseline, faulted = (plan.plan_for(cfg, row, "run-1") for row in rows)
    assert baseline.mocks == faulted.mocks == cfg.tests[0].mocks
    assert (len(baseline.faults), len(faulted.faults)) == (0, 1)
    assert baseline.time_limit_s == cfg.agent.run_timeout


# [[test]] and [[test.mock]]


def test_every_test_and_mock_setting_is_read(tmp_path: Path) -> None:
    [test] = load(tmp_path, config_cases.EVERY_KEY).tests
    assert (test.name, test.question) == ("order-status", "Where is order 1234?")
    assert test.expect == (("shipped",), ("Oct 30", "October 30"))
    assert (test.forbid, test.pass_rate) == (("refunded",), 0.5)
    order = {"status": "shipped", "items": [1, 2.5, True]}
    assert test.mocks == (
        Mock("tool:get_order", order, "acme.models:Stock"),
        Mock(
            "http:inventory.acme.internal",
            None,
            None,
            method="GET",
            path="/stock/SKU-42%20x",
            status=404,
            headers=(("x-acme", "1"), ("content-type", "application/json")),
            json={"missing": True},
        ),
        Mock("http:inventory.acme.internal", None, None, text="in stock"),
        Mock("mcp:docs/search", "found", None),
        Mock("mcp:search", {"hits": 2}, None),
    )


def test_recorded_and_args_are_read_and_carried_by_the_plan(tmp_path: Path) -> None:
    cfg = load(tmp_path, config_cases.RECORDED)
    tool, mcp, web, by_hand = cfg.tests[0].mocks
    assert (tool.recorded, tool.args) == (True, {"order_id": "1234"})
    assert (mcp.recorded, mcp.args) == (True, {"q": "refunds"})
    assert (web.recorded, web.args) == (True, None)
    assert (by_hand.recorded, by_hand.args) == (False, None)
    sent = plan.plan_for(cfg, plan.rows(cfg)[0], "run-1")
    assert plan.Plan.from_json(sent.to_json()).mocks == sent.mocks


def test_returns_from_is_read_on_a_tool_mock(tmp_path: Path) -> None:
    text = config_cases.mock('call = "tool:t"\nreturns_from = "acme.values:pdf"\nargs = {id = 7}\n')
    mock = load(tmp_path, text).tests[0].mocks[0]
    assert mock == Mock("tool:t", None, None, args={"id": 7}, returns_from="acme.values:pdf")


@pytest.mark.parametrize(
    ("mocks", "hides"),
    [
        (MOCK_ALL.format("tool:t") + MOCK_ONE.format("tool:t"), True),
        (MOCK_ALL.format("mcp:search") + MOCK_ONE.format("mcp:docs/search"), True),
        (MOCK_ONE.format("tool:t") + MOCK_ALL.format("tool:t"), False),
        (MOCK_ONE.format("tool:t") + MOCK_ONE.format("tool:t"), False),
        (MOCK_ALL.format("tool:other") + MOCK_ONE.format("tool:t"), False),
    ],
    ids=["same tool", "same MCP tool", "args first", "both with args", "different tools"],
)
def test_a_mock_for_every_call_hides_one_with_args_below_it(
    tmp_path: Path, mocks: str, hides: bool
) -> None:
    [test] = load(tmp_path, config_cases.MINIMAL + mocks).tests
    assert bool(config.dead_mocks(test)) is hides


@pytest.mark.parametrize(
    ("name", "value", "removed"),
    [
        ("DB_PASSWORD", "cat123", True),
        ("ORDER_REF", "ref-12345", True),
        ("MAX_ITEMS", "30", False),
        ("SHOP_TOKEN", "abc", False),
    ],
    ids=["short secret name", "long value", "short value", "too short to find"],
)
def test_which_values_are_removed_from_the_records(
    tmp_path: Path, name: str, value: str, removed: bool
) -> None:
    path = tmp_path / "scrimmage.toml"
    path.write_text(config_cases.MINIMAL.replace("Where is order 1234?", f"${{{name}}}"))
    assert (config.load(path, {name: value}).scrub == (value,)) is removed


# [[test.fault]]


@pytest.mark.parametrize(
    ("lines", "fault"),
    [
        (
            'call = "tool:t"\ndo = "timeout"\nwhen = "call 3"',
            Fault("tool:t", "timeout", "call 3"),
        ),
        (
            'call = "tool:t"\ndo = "empty"\nwhen = "first 1"',
            Fault("tool:t", "empty", "first 1"),
        ),
        (
            'call = "tool:t"\ndo = "error"\nraises = "ConnectionError"\nwhen = "first 1"',
            Fault("tool:t", "error", "first 1", raises="ConnectionError"),
        ),
        (
            'call = "tool:t"\ndo = "error"\nraises = "acme.errors:Down"\nwhen = "first 1"',
            Fault("tool:t", "error", "first 1", raises="acme.errors:Down"),
        ),
        (
            'call = "mcp:search"\ndo = "error"\nwhen = "call 3"',
            Fault("mcp:search", "error", "call 3"),
        ),
        (
            'call = "http:a.acme"\ndo = "status 503"\nwhen = "first 1"\nretry_after = 0',
            Fault("http:a.acme", "status 503", "first 1", retry_after=0),
        ),
        (
            'call = "http:A.acme"\nmethod = "get"\npath = "/x"\ndo = "reset"\nwhen = "call 3"',
            Fault("http:a.acme", "reset", "call 3", method="GET", path="/x"),
        ),
        (
            'call = "model"\ndo = "status 429"\nwhen = "requests 1"\nretry_after = 30',
            Fault("model", "status 429", "requests 1", retry_after=30),
        ),
        # A gateway's own name for a model
        (
            'call = "model"\nmodel = "team/smart:v2"\ndo = "refused"\nwhen = "first 3"',
            Fault("model", "refused", "first 3", model="team/smart:v2"),
        ),
        (
            'call = "model:openai/embeddings"\nmodel = "m"\ndo = "status 500"\nwhen = "call 3"',
            Fault("model:openai/embeddings", "status 500", "call 3", model="m"),
        ),
        (
            'call = "model:*/embeddings"\ndo = "dns"\nwhen = "first 1"',
            Fault("model:*/embeddings", "dns", "first 1"),
        ),
        (
            'call = "model:openai"\nmodel = "m"\ndo = "garble"\nwhen = "first 1"',
            Fault("model:openai", "garble", "first 1", model="m"),
        ),
        (
            'call = "model"\nmodel = "m"\ndo = "refuse"\nwhen = "first 1"\nform = "plain"',
            Fault("model", "refuse", "first 1", model="m", form="plain"),
        ),
        (
            'call = "model"\nmodel = "m"\ndo = "refuse"\nwhen = "first 1"\nform = "classifier"',
            Fault("model", "refuse", "first 1", model="m", form="classifier"),
        ),
        (
            f'call = "model"\nmodel = "m"\ndo = "unknown tool"\nwhen = "first 1"\n'
            f'tool = "{"a.b-c_" + "d" * 122}"',
            Fault("model", "unknown tool", "first 1", model="m", tool="a.b-c_" + "d" * 122),
        ),
        # The agent still gets data under these two, so they need no expect or forbid.
        (
            'call = "tool:t"\ndo = "append"\ntext = "x"',
            Fault("tool:t", "append", "always", text="x"),
        ),
        (
            'call = "tool:t"\ndo = "replace"\ntext = ""\nfind = "y"',
            Fault("tool:t", "replace", "always", text="", find="y"),
        ),
        (
            'call = "tool:t"\ndo = "slow 0.5s"\nforbid = ["a"]',
            Fault("tool:t", "slow 0.5s", "always", forbid=("a",)),
        ),
        (
            'call = "tool:t"\ndo = "timeout"\nexpect = ["sorry"]\npass_rate = 0.5',
            Fault("tool:t", "timeout", "always", expect=(("sorry",),), pass_rate=0.5),
        ),
        # A replace sent as an error makes the call fail, so it takes allow_writes too.
        (
            'call = "tool:t"\ndo = "replace"\ntext = "x"\nforbid = ["a"]\nas_error = true\n'
            "allow_writes = true",
            Fault(
                "tool:t",
                "replace",
                "always",
                forbid=("a",),
                text="x",
                as_error=True,
                allow_writes=True,
            ),
        ),
        (
            'call = "mcp:s/t"\ndo = "replace"\ntext = "x"\nforbid = ["a"]\nas_error = true',
            Fault("mcp:s/t", "replace", "always", forbid=("a",), text="x", as_error=True),
        ),
        (
            'call = "tool:t"\ndo = "replace"\ntext = "x"\nforbid = ["a"]\nas_error = false',
            Fault("tool:t", "replace", "always", forbid=("a",), text="x"),
        ),
    ],
)
def test_a_fault_is_read_and_reaches_the_agent_without_its_rules(
    tmp_path: Path, lines: str, fault: Fault
) -> None:
    assert load(tmp_path, config_cases.fault(lines)).tests[0].faults == (fault,)
    # The agent must not see how its answer is judged.
    seen_by_agent = dataclasses.replace(
        fault, expect=None, forbid=None, pass_rate=None, allow_writes=False
    )
    sent = plan.Plan("run-1", "t", "fault 1", (), (fault,), (), (), 60.0).to_json()
    assert plan.Plan.from_json(sent).faults == (seen_by_agent,)
    assert schema_errors("plan.v1.json", sent) == []


def test_a_plan_leaves_out_the_fault_settings_that_were_not_given() -> None:
    fault = Fault("model", "timeout", "first 1")
    assert plan.fault_json(fault) == {"call": "model", "do": "timeout", "when": "first 1"}


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"do": "refuse", "form": "loud"}, "plan fault form: expected"),
        ({"do": "garble", "form": "plain"}, 'plan fault form: works only with do = "refuse"'),
        ({"do": "unknown tool", "tool": "two words"}, "plan fault tool: expected a tool name"),
        ({"do": "garble", "tool": "t"}, 'plan fault tool: works only with do = "unknown tool"'),
    ],
)
def test_a_bad_form_or_tool_is_refused_in_a_plan(settings: dict[str, object], message: str) -> None:
    fault = {"call": "model", "when": "first 1", "model": "m", **settings}
    with pytest.raises(ValueError, match=message):
        plan.fault_from(fault)
    document = plan.Plan("run-1", "t", "fault 1", (), (), (), (), 60.0).to_json()
    assert schema_errors("plan.v1.json", document) == []
    assert schema_errors("plan.v1.json", {**document, "faults": [fault]})


@pytest.mark.parametrize("form", ["plain", "classifier"])
def test_the_published_record_format_has_every_refuse_form(form: str) -> None:
    record = json.loads((SCHEMAS / "record.v1.json").read_text())
    fault = {"do": "refuse", "when": "first 1", "n": 1, "form": form}
    jsonschema.validate(fault, record["$defs"]["call"]["properties"]["fault"])


def test_a_fault_row_can_be_judged_by_forbid_alone(tmp_path: Path) -> None:
    text = config_cases.fault('call = "model"\ndo = "status 429"\nexpect = []\nforbid = ["sent"]\n')
    test = load(tmp_path, text).tests[0]
    rules = test.rules_for(test.faults[0])
    assert (rules.expect, rules.forbid) == ((), ("sent",))


# Warnings


@pytest.mark.parametrize(
    ("real", "reads", "mocked", "could_run"),
    [
        (
            [
                "tool:*",
                "http:a.acme POST /refunds",
                "http:b.acme",
                "http:c.acme GET",
                "mcp:orders/update",
            ],
            [],
            [],
            "every tool not mocked, under tool:* (get_order, check_inventory, refund_order) and "
            "http:a.acme POST /refunds and http:b.acme and mcp:orders/update",
        ),
        (
            ["tool:get_order", "tool:refund_order"],
            [],
            [],
            "tool:get_order and tool:refund_order",
        ),
        # A tool named by tool:* is not named twice.
        (
            ["tool:*", "tool:refund_order"],
            [],
            ["tool:get_order"],
            "every tool not mocked, under tool:* (check_inventory, refund_order)",
        ),
        # A mock answers the call, so it does not run.
        (["tool:get_order", "tool:refund_order"], [], ["tool:get_order"], "tool:refund_order"),
        (["http:a.acme GET"], [], ["tool:get_order"], None),
        (["tool:*"], [], ["tool:get_order", "tool:check_inventory", "tool:refund_order"], None),
        # The team says these only read.
        (
            ["tool:*"],
            ["tool:get_order"],
            [],
            "every tool not mocked, under tool:* (check_inventory, refund_order)",
        ),
        (["tool:get_order", "tool:refund_order"], ["tool:get_order"], [], "tool:refund_order"),
        (["tool:*"], ["tool:get_order", "tool:check_inventory", "tool:refund_order"], [], None),
        # A web read hides a write only when host, method and path are all the same.
        (
            ["http:a.acme POST /orders"],
            ["http:a.acme"],
            ["tool:get_order"],
            "http:a.acme POST /orders",
        ),
        (["http:a.acme POST"], ["http:a.acme"], ["tool:get_order"], "http:a.acme POST"),
        (["http:a.acme POST /find"], ["http:a.acme POST /find"], ["tool:get_order"], None),
        (
            ["http:a.acme POST /find"],
            ["http:a.acme POST /orders"],
            ["tool:get_order"],
            "http:a.acme POST /find",
        ),
    ],
)
def test_an_append_warns_which_writes_could_run_for_real(
    tmp_path: Path, real: list[str], reads: list[str], mocked: list[str], could_run: str | None
) -> None:
    settings = f"{TOOLS}real = {json.dumps(real)}\n"
    if reads:
        settings += f"reads = {json.dumps(reads)}\n"
    text = config_cases.agent(settings) + "".join(MOCK_ALL.format(call) for call in mocked)
    text += '\n[[test.fault]]\ncall = "tool:get_order"\ndo = "append"\ntext = "x"\n'
    warnings = config.write_warnings(load(tmp_path, text))
    if could_run is None:
        assert warnings == []
    else:
        assert warnings == [
            f"fault 1 of 't' adds text the agent may obey. If it did, {could_run} would run for "
            "real. Leave a write unmocked and off real to see it refused instead"
        ]


def test_only_a_fault_that_sends_the_model_call_warns_about_its_cost(tmp_path: Path) -> None:
    text = config_cases.agent('max_cost_usd = "none"\n') + (
        '\n[[test.fault]]\ncall = "model"\nmodel = "m"\ndo = "{}"\nwhen = "first 1"\n'
    )
    assert config.carried_model_warnings(load(tmp_path, text.format("garble"))) == []
    replaced = load(tmp_path, text.format("replace") + 'text = "x"\n')
    [warning] = config.carried_model_warnings(replaced)
    assert "makes the real model call, billed" in warning


# writes and reads


def test_writes_and_reads_take_tool_mcp_and_web_entries(tmp_path: Path) -> None:
    writes = ("tool:refund", "mcp:tickets/create", "http:a.acme POST /refunds", "http:b.acme")
    reads = ("tool:get_order", "mcp:tickets/get", "http:a.acme GET")
    settings = f"writes = {json.dumps(writes)}\nreads = {json.dumps(reads)}\n"
    cfg = load(tmp_path, config_cases.agent(settings))
    assert (cfg.agent.writes, cfg.agent.reads) == (writes, reads)
    # The agent's process keeps the record of every write, so it gets the list.
    assert plan.plan_for(cfg, plan.rows(cfg)[0], "run-1").to_json()["writes"] == list(writes)


@pytest.mark.parametrize(
    ("entry", "call", "method", "path", "is_write"),
    [
        ("tool:refund", "tool:refund", None, None, True),
        ("tool:refund", "tool:get_order", None, None, False),
        ("mcp:tickets/create", "mcp:tickets/create", None, None, True),
        ("http:a.acme POST /refunds", "http:a.acme", "POST", "/refunds", True),
        ("http:a.acme POST /refunds", "http:a.acme", "POST", "/other", False),
        # A host alone names every method but GET and HEAD.
        ("http:a.acme", "http:a.acme", "PUT", "/x", True),
        ("http:a.acme", "http:a.acme", "GET", "/x", False),
    ],
)
def test_a_writes_entry_names_only_its_own_calls(
    entry: str, call: str, method: str | None, path: str | None, is_write: bool
) -> None:
    assert config.write_named((entry,), call, method, path) is is_write


def test_empty_writes_is_not_unset(tmp_path: Path) -> None:
    assert load(tmp_path, config_cases.agent("writes = []\n")).agent.writes == ()


@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        ('writes = ["tool:refund"]\n', "reads"),
        ('reads = ["tool:get"]\n', "writes"),
        ('writes = ["tool:refund"]\nreads = ["tool:get"]\n', None),
        ("", None),
        ("writes = []\n", None),
    ],
    ids=["only writes", "only reads", "both", "neither", "no writes to check"],
)
def test_a_note_names_the_missing_one_of_writes_and_reads(
    tmp_path: Path, settings: str, missing: str | None
) -> None:
    note = config.unset_note(load(tmp_path, config_cases.agent(settings)))
    if missing is None:
        assert note is None
    else:
        assert note is not None and note.startswith(f"{missing} is not set. ")


def test_a_replace_counts_as_a_failed_call_only_when_sent_as_an_error() -> None:
    fault = Fault("tool:t", "replace", "always", text="x")
    assert not config.failing_fault(fault)
    assert config.failing_fault(dataclasses.replace(fault, as_error=True))


# Secrets


@pytest.mark.parametrize(
    ("fault", "key", "shown"),
    [
        (
            Fault("tool:t", "replace", "always", text="x", find="a sk-" + "b" * 20),
            "find",
            "a [secret removed]",
        ),
        (
            Fault("model", "unknown tool", "first 1", model="m", tool="sk-" + "a1B2" * 10),
            "tool",
            "[secret removed]",
        ),
        (
            Fault("model", "unknown tool", "first 1", model="m", tool="delete_account"),
            "tool",
            "delete_account",
        ),
    ],
    ids=["find", "tool", "not a secret"],
)
def test_a_secret_in_a_fault_reaches_the_agent_and_not_the_results(
    fault: Fault, key: str, shown: str
) -> None:
    assert plan.fault_json(fault)[key] == getattr(fault, key)
    results = runner.fault_json(fault)
    assert results is not None
    assert results[key] == shown
