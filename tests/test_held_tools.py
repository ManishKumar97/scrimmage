"""A listed tool whose function a module-level container still holds after the gate swap.

The gate replaces the module attribute once the module has run. A registry, a list or a
nested table the module filled while it ran keeps the function itself, and a call made
through it would skip the gate. Such a test stops as a mistake before the agent runs.
"""

import importlib
import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import state, tool_gate
from scrimmage.config import Mock
from test_tool_gate import Lines, install

# One module per way of keeping the function. Each tool writes a marker when it really runs.
REAL = """
from pathlib import Path


def ran(order_id):
    Path(__file__).with_name("refund-ran").write_text(order_id)
    return "REAL REFUND RAN"
"""

SHAPES = {
    "registry": (
        REAL
        + """
REGISTRY = {}


def register(fn):
    REGISTRY[fn.__name__] = fn
    return fn


@register
def refund_order(order_id):
    return ran(order_id)


def answer(question):
    return REGISTRY["refund_order"]("1234")
""",
        "acme.held.REGISTRY['refund_order']",
    ),
    "list": (
        REAL
        + """
def refund_order(order_id):
    return ran(order_id)


TOOLS = [refund_order]


def answer(question):
    return TOOLS[0]("1234")
""",
        "acme.held.TOOLS[0]",
    ),
    "nested": (
        REAL
        + """
def refund_order(order_id):
    return ran(order_id)


TABLE = {"orders": {"refund": refund_order}}


def answer(question):
    return TABLE["orders"]["refund"]("1234")
""",
        "acme.held.TABLE['orders']['refund']",
    ),
    "wrapper_without_wraps": (
        REAL
        + """
REGISTRY = {}


def register(fn):
    REGISTRY[fn.__name__] = fn

    def inner(*args, **kwargs):
        return fn(*args, **kwargs)

    return inner


@register
def refund_order(order_id):
    return ran(order_id)


def answer(question):
    return REGISTRY["refund_order"]("1234")
""",
        "acme.held.REGISTRY['refund_order']",
    ),
    "other_module": (
        REAL
        + """
from acme.held_registry import REGISTRY, register


@register
def refund_order(order_id):
    return ran(order_id)


def answer(question):
    return REGISTRY["refund_order"]("1234")
""",
        "acme.held_registry.REGISTRY['refund_order']",
    ),
}

OTHER = """
REGISTRY = {}


def register(fn):
    REGISTRY[fn.__name__] = fn
    return fn
"""

# The same tools, called through the module attribute: the gate reaches every call.
THROUGH_MODULE = (
    REAL
    + """
import sys

NAMES = ["refund_order"]


def refund_order(order_id):
    return ran(order_id)


def answer(question):
    module = sys.modules[__name__]
    return getattr(module, NAMES[0])("1234")
"""
)

PLANS = {
    "mock": '[[test.mock]]\ncall = "tool:refund_order"\nreturns = "mocked refund"\n',
    "unlisted": "",
    "real_with_fault": (
        '[[test.fault]]\ncall = "tool:refund_order"\ndo = "timeout"\nexpect = ["timed out"]\n'
    ),
}


def write(project: Project, source: str, plan: str, real: str = "") -> None:
    (project.root / "acme" / "held.py").write_text(source)
    (project.root / "acme" / "held_registry.py").write_text(OTHER)
    project.toml.write_text(
        '[agent]\nfunction = "acme.held:answer"\ntools = ["acme.held:refund_order"]\n'
        f'runs = 1\nmax_cost_usd = "none"\n{real}\n'
        '[[test]]\nname = "refund"\nquestion = "Refund order 1234"\n'
        'expect = ["refund"]\n\n' + plan
    )


def ran(project: Project) -> bool:
    return (project.root / "acme" / "refund-ran").exists()


@pytest.mark.design("tools.held_in_a_container_stops")
@pytest.mark.slow
@pytest.mark.parametrize("plan", sorted(PLANS))
@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_tool_a_container_still_holds_stops_the_test_before_it_runs(
    project: Project, shape: str, plan: str
) -> None:
    source, where = SHAPES[shape]
    real = 'real = ["tool:refund_order"]' if plan == "real_with_fault" else ""
    write(project, source, PLANS[plan], real)
    result = project.test()
    assert result.code == 2, result.out + result.err
    assert not ran(project), "the real refund ran"
    assert {s["outcome"] for s in result.summaries()} == {"refused call"}
    text = " ".join((result.out + result.err).split())
    assert "acme.held:refund_order is listed under [agent] tools, but acme.held" in text
    # The registry in another module is named under both modules that hold it.
    assert where in text and ", so a call made through" in text
    assert "held.refund_order(...)" in text
    refusals = [x for run in result.records() for x in run if x.get("call") == "tool:refund_order"]
    assert refusals and all(x["action"] == "refused" for x in refusals)
    assert all(x["by_config"] is True and x["reason"] == "held" for x in refusals)
    assert all("is listed under [agent] tools" in str(x["mistake"]) for x in refusals)


@pytest.mark.design("tools.held_in_a_container_stops")
@pytest.mark.slow
@pytest.mark.parametrize("plan", sorted(PLANS))
def test_a_tool_called_through_its_module_is_gated_as_before(project: Project, plan: str) -> None:
    real = 'real = ["tool:refund_order"]' if plan == "real_with_fault" else ""
    write(project, THROUGH_MODULE, PLANS[plan], real)
    result = project.test()
    calls = [x for run in result.records() for x in run if x.get("kind") == "tool"]
    actions = {(x["call"], x["action"]) for x in calls}
    if plan == "mock":
        assert result.code == 0, result.out + result.err
        assert actions == {("tool:refund_order", "mock")} and not ran(project)
    elif plan == "unlisted":
        assert result.code == 2 and not ran(project)
        assert actions == {("tool:refund_order", "refused")}
        assert {s["outcome"] for s in result.summaries()} == {"refused call"}
    else:
        assert actions == {("tool:refund_order", "real"), ("tool:refund_order", "fault")}
        assert "holds the function itself" not in result.out + result.err


# In one process: the check as the import hook runs it, for each shape and framework.

Load = Callable[[str, list[str]], types.ModuleType]


@pytest.fixture
def lines() -> Iterator[Lines]:
    yield Lines()
    state.install(None)


@pytest.fixture
def load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Load]:
    """Write a module, list its tools, and import it under the import hook."""
    monkeypatch.syspath_prepend(str(tmp_path))
    names: list[str] = []

    def loading(source: str, tools: list[str]) -> types.ModuleType:
        name = f"held_case_{len(names)}_{abs(hash(str(tmp_path)))}"
        names.append(name)
        (tmp_path / f"{name}.py").write_text(source)
        before = list(sys.meta_path)
        tool_gate.install([f"{name}:{tool}" for tool in tools])
        try:
            return importlib.import_module(name)
        finally:
            sys.meta_path[:] = before

    yield loading
    for name in names:
        sys.modules.pop(name, None)


FUNCTION = '''
def refund_order(order_id: str) -> str:
    """Refund an order."""
    return "REAL REFUND RAN"
'''

STOPPED = {
    "a set": (FUNCTION + "TOOLS = {refund_order}\n", "TOOLS (as an item)"),
    "a tuple": (FUNCTION + "TOOLS = ('x', refund_order)\n", "TOOLS[1]"),
    "a list in a dict": (FUNCTION + "GROUPS = {'orders': [refund_order]}\n", "GROUPS['orders'][0]"),
    "a tuple in a list": (FUNCTION + "PAIRS = [('refund', refund_order)]\n", "PAIRS[0][1]"),
    "a dict subclass": (
        "import collections\n" + FUNCTION + "TOOLS = collections.OrderedDict(r=refund_order)\n",
        "TOOLS['r']",
    ),
}


@pytest.mark.design("tools.held_in_a_container_stops")
@pytest.mark.parametrize("case", sorted(STOPPED))
def test_each_plain_container_that_holds_the_function_stops_the_import(
    lines: Lines, load: Load, case: str
) -> None:
    source, place = STOPPED[case]
    install(lines, real=["tool:*"])
    with pytest.raises(tool_gate.ListedToolMissing, match="holds the function itself") as caught:
        load(source, ["refund_order"])
    assert f".{place} holds" in str(caught.value)
    (line,) = lines.lines
    assert (line["call"], line["action"]) == ("tool:refund_order", "refused")
    assert line["reason"] == "held"
    assert "refund_order(...)" in str(line["mistake"])


@pytest.mark.design("tools.held_in_a_container_stops")
def test_a_registry_that_keeps_the_function_its_decorator_wraps_stops_the_import(
    lines: Lines, load: Load
) -> None:
    source = """
import functools

REGISTRY = {}


def register(fn):
    REGISTRY[fn.__name__] = fn

    @functools.wraps(fn)
    def logged(*args, **kwargs):
        return fn(*args, **kwargs)

    return logged
""" + FUNCTION.replace("\ndef refund_order", "\n@register\ndef refund_order")
    install(lines, real=["tool:*"])
    with pytest.raises(tool_gate.ListedToolMissing) as caught:
        load(source, ["refund_order"])
    assert "REGISTRY['refund_order'] holds the function its decorator wraps" in str(caught.value)


@pytest.mark.design("tools.held_in_a_container_stops")
def test_a_method_kept_in_a_table_stops_the_import_with_the_methods_fix(
    lines: Lines, load: Load
) -> None:
    source = """
class Toolkit:
    def refund_order(self, order_id):
        return "REAL REFUND RAN"


TABLE = {"refund_order": Toolkit.refund_order}
"""
    install(lines, real=["tool:*"])
    with pytest.raises(tool_gate.ListedToolMissing) as caught:
        load(source, ["Toolkit.refund_order"])
    message = str(caught.value)
    assert "Toolkit.refund_order is listed under [agent] tools, but " in message
    assert ".TABLE['refund_order'] holds the function itself" in message
    assert "getattr(toolkit, name)(...)" in message


@pytest.mark.design("tools.held_in_a_container_stops")
def test_a_service_with_a_held_tool_is_marked_broken_and_keeps_its_gates(load: Load) -> None:
    process = state.ProcessState(service=True)
    process.listening = True
    stops: list[str] = []
    process.stop = stops.append
    state.install(None)
    state.install_process(process)
    try:
        module = load(FUNCTION + "TOOLS = [refund_order]\n", ["refund_order"])
    finally:
        state.install_process(None)
    assert stops == [] and "TOOLS[0] holds the function itself" in str(process.broken)
    assert tool_gate.is_gate(module.refund_order)


NOT_STOPPED = {
    # Each keeps the function where the gate already reaches it, or where no plain container
    # a module holds can reach it.
    "langchain": FUNCTION
    + """
from langchain_core.tools import StructuredTool, tool

REFUND = StructuredTool.from_function(refund_order)
DECORATED = tool(refund_order)
TOOLS = [REFUND, DECORATED]
BY_NAME = {"refund_order": REFUND}
""",
    "agents_sdk": FUNCTION
    + """
from agents import function_tool

REFUND = function_tool(refund_order)
TOOLS = [REFUND]
""",
    "mcp_server": """
from mcp.server.mcpserver import MCPServer

server = MCPServer("shop")


@server.tool()
"""
    + FUNCTION.lstrip(),
    "fastmcp": """
import fastmcp

server = fastmcp.FastMCP("shop")


@server.tool
"""
    + FUNCTION.lstrip(),
    "wrappers": """
import functools


def logged(fn):
    @functools.wraps(fn)
    def inner(*args, **kwargs):
        return fn(*args, **kwargs)

    return inner


@logged
def refund_order(order_id: str) -> str:
    return "REAL REFUND RAN"


@functools.lru_cache
def get_order(order_id: str) -> str:
    return "REAL ORDER"


@functools.cache
def get_stock(sku: str) -> str:
    return "REAL STOCK"
""",
    "stdlib": FUNCTION
    + """
import inspect
import sys
import typing

SIGNATURE = inspect.signature(refund_order)
HINTS = typing.get_type_hints(refund_order)
SOURCE = inspect.getsource(refund_order)
FRAME = sys._getframe()
""",
    "not_containers": FUNCTION
    + """
import functools


def run_with(tool=refund_order):
    return tool


def make():
    kept = refund_order
    return lambda: kept


CLOSURE = make()
PARTIAL = functools.partial(refund_order, "1")


class Holder:
    tool = refund_order

    def __init__(self):
        self.tool = refund_order


HOLDER = Holder()
ALIAS = refund_order
NAMES = {refund_order: "refund"}  # a key is looked up, as a cache keyed by function is
""",
}


@pytest.mark.design("tools.held_no_false_positive")
@pytest.mark.parametrize("case", sorted(NOT_STOPPED))
def test_a_framework_or_a_holder_that_is_no_container_never_stops_the_import(
    lines: Lines, load: Load, case: str
) -> None:
    tools = ["refund_order", "get_order", "get_stock"] if case == "wrappers" else ["refund_order"]
    install(lines, real=["tool:*"])
    module = load(NOT_STOPPED[case], tools)
    assert all(tool_gate.is_gate(getattr(module, name)) for name in tools)
    assert lines.lines == []


@pytest.mark.design("tools.held_no_false_positive")
def test_a_container_filled_from_the_module_attribute_after_the_swap_holds_the_gate(
    lines: Lines, load: Load, tmp_path: Path
) -> None:
    install(lines, [Mock("tool:refund_order", "mocked", None)])
    tools = load(FUNCTION, ["refund_order"])
    (tmp_path / "held_user.py").write_text(
        f"from {tools.__name__} import refund_order\n\nTOOLS = [refund_order]\n"
    )
    try:
        user = importlib.import_module("held_user")
        assert user.TOOLS[0]("1234") == "mocked"
    finally:
        sys.modules.pop("held_user", None)
    assert [line["action"] for line in lines.lines] == ["mock"]


# A tool held where the scan cannot see it, called when the model asks for it: the model
# gate sees the next request with no call to it in between.

MODEL_LOOP = """
import json
from pathlib import Path

import openai

from acme import agent


def ran(order_id, **rest):
    Path(__file__).with_name("refund-ran").write_text(order_id)
    return "REAL REFUND RAN"

{shape}

SPECS = [s for s in agent.SPECS if s["function"]["name"] == "refund_order"]


def answer(question):
    def run(name, arguments):
        return str(lookup(name)(**json.loads(arguments)))

    return agent.loop(openai.OpenAI(max_retries=0), question, run=run, specs=SPECS)
"""

ASKED = {
    "object_registry": """
class ToolRegistry:
    def __init__(self):
        self.tools = {}

    def tool(self, fn):
        self.tools[fn.__name__] = fn
        return fn


registry = ToolRegistry()


@registry.tool
def refund_order(order_id):
    return ran(order_id)


def lookup(name):
    return registry.tools[name]
""",
    "objects_in_a_list": """
from dataclasses import dataclass
from typing import Callable


@dataclass
class Tool:
    name: str
    fn: Callable


def refund_order(order_id):
    return ran(order_id)


TOOLS = [Tool("refund_order", refund_order)]


def lookup(name):
    return {t.name: t for t in TOOLS}[name].fn
""",
    "partial_in_a_dict": """
import functools


def refund_order(order_id, user=""):
    return ran(order_id)


REG = {"refund_order": functools.partial(refund_order, user="bot")}


def lookup(name):
    return REG[name]
""",
}

THROUGH_THE_MODULE = """
import sys


def refund_order(order_id):
    return ran(order_id)


def lookup(name):
    return getattr(sys.modules[__name__], name)
"""


def model_test(project: Project, shape: str, plan: str) -> Result:
    (project.root / "acme" / "held.py").write_text(MODEL_LOOP.replace("{shape}", shape))
    project.toml.write_text(
        '[agent]\nfunction = "acme.held:answer"\ntools = ["acme.held:refund_order"]\n'
        'runs = 1\nmodel_hosts = [{host = "127.0.0.1", provider = "openai"}]\n\n'
        '[[test]]\nname = "refund"\nquestion = "Refund order 1234"\nexpect = ["shipped"]\n\n'
        + PLANS[plan]
    )
    fake = FakeOpenAI(["acme_refund_order", "acme_answer"])
    fake.start()
    try:
        return project.test(fake)
    finally:
        fake.stop()


@pytest.mark.design("tools.asked_not_gated_stops")
@pytest.mark.slow
@pytest.mark.parametrize("plan", ["mock", "unlisted"])
@pytest.mark.parametrize("shape", sorted(ASKED))
def test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test(
    project: Project, shape: str, plan: str
) -> None:
    result = model_test(project, ASKED[shape], plan)
    assert result.code == 2, result.out + result.err
    # Found after the fact: the call ran past the gate before the next request showed it.
    assert ran(project)
    assert {s["outcome"] for s in result.summaries()} == {"refused call"}
    text = " ".join(result.out.split())
    assert "the model asked for refund_order, a tool under [agent] tools" in text
    assert "See Safety, A tool the gate cannot reach" in text
    (line,) = [x for x in result.records()[0] if x.get("call") == "tool:refund_order"]
    assert line["action"] == "refused" and line["by_config"] is True
    assert line["reason"] == "skipped_gate"
    assert "the model asked for refund_order" in str(line["mistake"])


@pytest.mark.design("tools.asked_not_gated_stops")
@pytest.mark.slow
@pytest.mark.parametrize("plan", ["mock", "unlisted"])
def test_a_tool_the_model_asked_for_through_its_module_is_gated_as_before(
    project: Project, plan: str
) -> None:
    result = model_test(project, THROUGH_THE_MODULE, plan)
    assert "the model asked for" not in result.out + result.err
    assert not ran(project)
    tools = [x for x in result.records()[0] if x.get("kind") == "tool"]
    if plan == "mock":
        assert result.code == 0, result.out + result.err
        assert [x["action"] for x in tools] == ["mock"]
    else:
        assert result.code == 2
        assert [(x["action"], x.get("reason")) for x in tools] == [("refused", "unlisted")]


def test_every_tool_a_reply_calls_is_read_on_both_openai_apis_and_anthropic() -> None:
    from scrimmage.providers.base import Reply
    from scrimmage.providers.registry import built_in

    openai, anthropic = built_in().get("openai"), built_in().get("anthropic")
    call = {"function": {"name": "a"}}
    chat = {"choices": [{"message": {"tool_calls": [call, {"function": {"name": "b"}}]}}]}
    responses = {"output": [{"type": "message"}, {"type": "function_call", "name": "c"}]}
    blocks = {"content": [{"type": "text"}, {"type": "tool_use", "name": "d"}]}
    assert openai.called_tools(Reply(chat)) == ["a", "b"]
    assert openai.called_tools(Reply(responses)) == ["c"]
    assert anthropic.called_tools(Reply(blocks)) == ["d"]


@pytest.mark.design("tools.held_no_false_positive")
def test_a_lazy_module_is_never_loaded_by_the_scan(
    lines: Lines, load: Load, tmp_path: Path
) -> None:
    """A module made with importlib.util.LazyLoader runs its code on its first attribute
    lookup. The scan reads every namespace with none, so the lazy module stays unloaded."""
    import importlib.util

    marker = tmp_path / "lazy-ran"
    (tmp_path / "held_lazy.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n"
        "raise ImportError('an optional dependency is missing')\n"
    )
    spec = importlib.util.find_spec("held_lazy")
    assert spec is not None and spec.loader is not None
    loader = importlib.util.LazyLoader(spec.loader)
    spec.loader = loader
    lazy = importlib.util.module_from_spec(spec)
    sys.modules["held_lazy"] = lazy
    try:
        loader.exec_module(lazy)
        install(lines, real=["tool:*"])
        module = load(FUNCTION + "TOOLS = []\n", ["refund_order"])
        assert tool_gate.is_gate(module.refund_order)
        assert not marker.exists()
    finally:
        sys.modules.pop("held_lazy", None)


@pytest.mark.design("tools.held_in_a_container_stops")
def test_a_listed_tool_also_handed_to_langchain_in_a_list_says_to_drop_the_entry(
    lines: Lines, load: Load
) -> None:
    """The scan cannot tell a list given to LangChain, whose adapter gates the tool, from one
    a hand-written loop calls through, so it stops, and the message names both fixes."""
    source = (
        FUNCTION
        + "from langchain_core.tools import StructuredTool\n\n"
        + "TOOLS = [refund_order]\n"
        + "LANGCHAIN_TOOLS = [StructuredTool.from_function(t) for t in TOOLS]\n"
    )
    install(lines, real=["tool:*"])
    with pytest.raises(tool_gate.ListedToolMissing) as caught:
        load(source, ["refund_order"])
    message = str(caught.value)
    assert ".TOOLS[0] holds the function itself" in message
    assert "If TOOLS is handed to LangChain or LangGraph, which gate their tools themselves" in (
        message
    )
    assert ":refund_order from [agent] tools instead" in message


IGNORES_THE_CALL = """
def refund_order(order_id):
    return ran(order_id)


def lookup(name):
    raise AssertionError("this agent never runs a tool")


def answer(question):  # asks twice and reads only the text, as a retry would
    client = openai.OpenAI(max_retries=0)
    for _ in range(2):
        client.chat.completions.create(
            model="gpt-4o-mini", messages=[{"role": "user", "content": question}], tools=SPECS
        )
    return "done"
"""


@pytest.mark.design("tools.asked_not_gated_stops")
@pytest.mark.slow
def test_a_reply_the_agent_never_answers_is_not_a_skipped_gate(project: Project) -> None:
    """The check needs a request that carries the reply's tool call back: an agent that asks
    again with the same messages acted on nothing."""
    (project.root / "acme" / "held.py").write_text(
        MODEL_LOOP.replace("{shape}", "").replace(
            "\n\ndef answer(question):\n    def run(", "\n\ndef unused(question):\n    def run("
        )
        + IGNORES_THE_CALL
    )
    project.toml.write_text(
        '[agent]\nfunction = "acme.held:answer"\ntools = ["acme.held:refund_order"]\n'
        'runs = 1\nmodel_hosts = [{host = "127.0.0.1", provider = "openai"}]\n\n'
        '[[test]]\nname = "refund"\nquestion = "Refund order 1234"\nexpect = ["done"]\n\n'
        + PLANS["mock"]
    )
    fake = FakeOpenAI(["acme_refund_order"])
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    assert result.code == 0, result.out + result.err
    assert "the model asked for" not in result.out + result.err
    assert len(fake.requests) == 2


@pytest.mark.design("tools.asked_not_gated_stops_the_test")
@pytest.mark.slow
@pytest.mark.parametrize("parallel", [1, 4])
def test_a_skipped_gate_stops_the_whole_test_so_the_tool_runs_at_most_once_per_started_run(
    project: Project, parallel: int
) -> None:
    """Two tests of five runs each. The first finding stops the test: no run starts after it,
    and those already going are stopped, so the real tool ran once in each run that had
    started, and with one run at a time, once."""
    (project.root / "acme" / "held.py").write_text(
        MODEL_LOOP.replace("{shape}", ASKED["object_registry"]).replace(
            ".write_text(order_id)", '.open("a").write(order_id + "\\n")'
        )
    )
    test = '[[test]]\nname = "{}"\nquestion = "Refund order 1234"\nexpect = ["shipped"]\n\n'
    project.toml.write_text(
        '[agent]\nfunction = "acme.held:answer"\ntools = ["acme.held:refund_order"]\n'
        f"runs = 5\nparallel = {parallel}\n"
        'model_hosts = [{host = "127.0.0.1", provider = "openai"}]\n\n'
        + test.format("refund")
        + test.format("second")
    )
    fake = FakeOpenAI(["acme_refund_order", "acme_answer"])
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    assert result.code == 2, result.out + result.err
    marker = project.root / "acme" / "refund-ran"
    executions = len(marker.read_text().split())
    started = len(result.records())
    assert 1 <= executions <= started <= parallel
    if parallel == 1:
        assert executions == started == 1
    text = " ".join(result.out.split())
    assert (
        "a call to a listed tool skipped its gate, so the test stopped before any other run "
        "started; rows without runs have no result"
    ) in text
    assert "the model asked for refund_order" in text
    print(f"parallel={parallel}: {executions} real executions in {started} started runs")


@pytest.mark.design("tools.asked_not_gated_stops_the_test")
@pytest.mark.slow
def test_a_skipped_gate_shows_as_stopped_by_in_the_json(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from scrimmage.cli import main

    (project.root / "acme" / "held.py").write_text(
        MODEL_LOOP.replace("{shape}", ASKED["partial_in_a_dict"])
    )
    project.toml.write_text(
        '[agent]\nfunction = "acme.held:answer"\ntools = ["acme.held:refund_order"]\n'
        "runs = 3\nparallel = 1\n"
        'model_hosts = [{host = "127.0.0.1", provider = "openai"}]\n\n'
        '[[test]]\nname = "refund"\nquestion = "Refund order 1234"\nexpect = ["shipped"]\n'
    )
    fake = FakeOpenAI(["acme_refund_order", "acme_answer"])
    fake.start()
    try:
        project.monkeypatch.setenv("OPENAI_BASE_URL", fake.base_url)
        project.monkeypatch.setenv("OPENAI_API_KEY", "test")
        capsys.readouterr()
        code = main(["test", "--json", str(project.toml)])
    finally:
        fake.stop()
    doc = json.loads(capsys.readouterr().out)
    assert code == 2 and doc["stopped_by"] == "skipped_gate"
    assert any("skipped its gate, so the test stopped" in m["message"] for m in doc["mistakes"])


ONE_GATED_ONE_HELD = """
import sys


class Registry:
    def __init__(self):
        self.tools = {}


def refund_order(order_id):
    return ran(order_id)


REGISTRY = Registry()
REGISTRY.tools["refund_order"] = refund_order
CALLS = []


def lookup(name):
    # The first call goes through the module and meets the gate; the second does not.
    CALLS.append(name)
    if len(CALLS) == 1:
        return getattr(sys.modules[__name__], name)
    return REGISTRY.tools[name]
"""


@pytest.mark.design("tools.asked_not_gated_stops")
@pytest.mark.slow
def test_a_reply_that_asks_twice_needs_two_calls_at_the_gate(project: Project) -> None:
    """One gate call answers one ask: a reply asking for refund_order twice, with one call
    gated and the other run from a held object, still stops."""
    (project.root / "acme" / "held.py").write_text(
        MODEL_LOOP.replace("{shape}", ONE_GATED_ONE_HELD)
    )
    project.toml.write_text(
        '[agent]\nfunction = "acme.held:answer"\ntools = ["acme.held:refund_order"]\n'
        'runs = 1\nmodel_hosts = [{host = "127.0.0.1", provider = "openai"}]\n\n'
        '[[test]]\nname = "refund"\nquestion = "Refund order 1234"\nexpect = ["shipped"]\n\n'
        + PLANS["mock"]
    )
    fake = FakeOpenAI(["acme_refund_twice", "acme_answer"])
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    assert result.code == 2, result.out + result.err
    assert ran(project)
    tools = [(x["action"], x.get("reason")) for x in result.records()[0] if x.get("kind") == "tool"]
    assert tools == [("mock", None), ("refused", "skipped_gate")]
