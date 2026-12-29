"""Tests of a listed tool that the agent's code also keeps where the gate cannot replace it.

Scrimmage replaces the function in its module. A copy the code made before that, such as in a
list of tools, still runs the real function, so Scrimmage stops the test and says where to look.
"""

import importlib
import importlib.util
import json
import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from conftest import Project
from fakes.openai_server import FakeOpenAI
from scrimmage import state, tool_gate
from scrimmage.cli import main
from scrimmage.config import Mock
from scrimmage.providers.base import Reply
from scrimmage.providers.registry import built_in
from test_tool_gate import Lines, install

StartFake = Callable[..., FakeOpenAI]
LoadShop = Callable[..., types.ModuleType]

# An agent with one tool, which adds a line to a file each time it really runs.
# CALLS lists the function to use for each tool call the model makes, in order.
AGENT = """
import functools
import json
from pathlib import Path

import openai

from acme import agent

SPECS = [spec for spec in agent.SPECS if spec["function"]["name"] == "refund_order"]


def refund_order(order_id):
    with Path(__file__).with_name("refunds").open("a") as file:
        file.write(order_id + "\\n")
    return "refunded"


HELD_COPY = functools.partial(refund_order)


def answer(question):
    calls = iter(CALLS)

    def run(name, arguments):
        return str(next(calls)(**json.loads(arguments)))

    return agent.loop(openai.OpenAI(max_retries=0), question, run=run, specs=SPECS)


def ask_twice_and_run_nothing(question):
    for _ in range(2):
        openai.OpenAI(max_retries=0).chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": question}],
            tools=SPECS,
        )
    return "shipped"
"""

SETTINGS = """
[agent]
function = "acme.held:answer"
tools = ["acme.held:refund_order"]
model_hosts = [{host = "127.0.0.1", provider = "openai"}]
runs = 1
"""
TEST = '\n[[test]]\nname = "refund"\nquestion = "Refund order 1234"\nexpect = ["shipped"]\n'
MOCK = '\n[[test.mock]]\ncall = "tool:refund_order"\nreturns = "mocked refund"\n'
FAULT = '\n[[test.fault]]\ncall = "tool:refund_order"\ndo = "timeout"\nexpect = ["timed out"]\n'
REAL = 'real = ["tool:refund_order"]\n'


def write_agent(project: Project, calls: str, settings: str) -> None:
    (project.root / "acme" / "held.py").write_text(AGENT.replace("CALLS", calls))
    project.toml.write_text(settings)


def real_refunds(project: Project) -> int:
    file = project.root / "acme" / "refunds"
    return len(file.read_text().splitlines()) if file.exists() else 0


# The whole command, with an agent that calls the tool through its module or through a copy.


@pytest.mark.slow
@pytest.mark.parametrize(
    "settings",
    [
        pytest.param(SETTINGS + TEST + MOCK, id="mocked"),
        pytest.param(SETTINGS + TEST, id="unlisted"),
        pytest.param(SETTINGS + REAL + TEST + FAULT, id="real with a fault"),
    ],
)
def test_a_tool_a_container_still_holds_stops_the_test_before_it_runs(
    project: Project, fake_openai: StartFake, settings: str
) -> None:
    write_agent(project, '[REGISTRY["refund_order"]]', settings)
    (project.root / "held_registry.py").write_text("REGISTRY = {}\n")
    with (project.root / "acme" / "held.py").open("a") as file:
        file.write("\n\nfrom held_registry import REGISTRY\n")
        file.write('REGISTRY["refund_order"] = refund_order\n')
    model = fake_openai([])

    result = project.test(model)
    assert result.code == 2
    assert model.requests == []
    assert real_refunds(project) == 0
    assert {summary["outcome"] for summary in result.summaries()} == {"refused call"}

    output = " ".join(result.out.split())
    assert (
        "acme.held:refund_order is listed under [agent] tools, but "
        "acme.held.REGISTRY['refund_order'] and held_registry.REGISTRY['refund_order'] "
        "hold the function itself"
    ) in output
    assert "call the tool through its module" in output
    assert "such as held.refund_order(...)" in output
    # LangChain gates its own tools, so there the fix is to drop the entry.
    assert "remove acme.held:refund_order from [agent] tools instead" in output

    for run in result.records():
        [line] = [line for line in run if line.get("call") == "tool:refund_order"]
        assert (line["action"], line["reason"], line["by_config"]) == ("refused", "held", True)
        assert "is listed under [agent] tools" in str(line["mistake"])


@pytest.mark.slow
@pytest.mark.parametrize(
    ("settings", "replies", "code", "actions", "refunds"),
    [
        pytest.param(
            SETTINGS + TEST + MOCK,
            ["acme_refund_order", "acme_answer"],
            0,
            {"mock"},
            0,
            id="mocked",
        ),
        pytest.param(SETTINGS + TEST, ["acme_refund_order"], 2, {"refused"}, 0, id="unlisted"),
        pytest.param(
            SETTINGS + REAL + TEST + FAULT,
            ["acme_refund_order", "acme_answer"],
            1,
            {"fault", "real"},
            1,
            id="real with a fault",
        ),
    ],
)
def test_a_tool_called_through_its_module_is_gated_as_before(
    project: Project,
    fake_openai: StartFake,
    settings: str,
    replies: list[str],
    code: int,
    actions: set[str],
    refunds: int,
) -> None:
    write_agent(project, "[refund_order]", settings)
    result = project.test(fake_openai(replies))
    assert result.code == code
    lines = [line for run in result.records() for line in run]
    assert {x["action"] for x in lines if x.get("call") == "tool:refund_order"} == actions
    assert real_refunds(project) == refunds


@pytest.mark.slow
def test_a_tool_the_model_asked_for_that_skipped_the_gate_stops_the_test(
    project: Project, fake_openai: StartFake
) -> None:
    write_agent(project, "[HELD_COPY]", SETTINGS + TEST + MOCK)
    result = project.test(fake_openai(["acme_refund_order"]))
    assert result.code == 2
    # Only the next model request shows that the gate was skipped, so the tool has run once.
    assert real_refunds(project) == 1
    assert [summary["outcome"] for summary in result.summaries()] == ["refused call"]
    output = " ".join(result.out.split())
    assert "the model asked for refund_order, a tool under [agent] tools" in output
    assert "See Safety, A tool the gate cannot reach" in output

    [run] = result.records()
    [line] = [line for line in run if line.get("call") == "tool:refund_order"]
    assert (line["action"], line["reason"]) == ("refused", "skipped_gate")
    assert line["by_config"] is True
    assert "the model asked for refund_order" in str(line["mistake"])


@pytest.mark.slow
def test_a_reply_that_asks_twice_needs_two_calls_at_the_gate(
    project: Project, fake_openai: StartFake
) -> None:
    write_agent(project, "[refund_order, HELD_COPY]", SETTINGS + TEST + MOCK)
    result = project.test(fake_openai(["acme_refund_twice"]))
    assert result.code == 2
    assert real_refunds(project) == 1
    [run] = result.records()
    lines = [line for line in run if line.get("call") == "tool:refund_order"]
    assert [line["action"] for line in lines] == ["mock", "refused"]
    assert lines[-1]["reason"] == "skipped_gate"


@pytest.mark.slow
def test_a_reply_the_agent_never_answers_is_not_a_skipped_gate(
    project: Project, fake_openai: StartFake
) -> None:
    write_agent(project, "[]", SETTINGS + TEST + MOCK)
    project.edit("acme.held:answer", "acme.held:ask_twice_and_run_nothing")
    model = fake_openai(["acme_refund_order"])
    result = project.test(model)
    assert result.code == 0
    assert len(model.requests) == 2


@pytest.mark.slow
@pytest.mark.parametrize("parallel", [1, 4])
def test_a_skipped_gate_stops_the_whole_test_so_the_tool_runs_at_most_once_per_started_run(
    project: Project, fake_openai: StartFake, parallel: int
) -> None:
    settings = SETTINGS.replace("runs = 1", f"runs = 5\nparallel = {parallel}")
    second_test = TEST.replace('name = "refund"', 'name = "second"')
    write_agent(project, "[HELD_COPY]", settings + TEST + second_test)
    result = project.test(fake_openai(["acme_refund_order"]))
    assert result.code == 2
    assert 1 <= real_refunds(project) <= len(result.records()) <= parallel
    output = " ".join(result.out.split())
    assert (
        "a call to a listed tool skipped its gate, so the test stopped before any other run "
        "started; rows without runs have no result"
    ) in output


@pytest.mark.slow
def test_a_skipped_gate_shows_as_stopped_by_in_the_json(
    project: Project, fake_openai: StartFake, capsys: pytest.CaptureFixture[str]
) -> None:
    write_agent(project, "[HELD_COPY]", SETTINGS + TEST)
    project.monkeypatch.setenv("OPENAI_BASE_URL", fake_openai(["acme_refund_order"]).base_url)
    project.monkeypatch.setenv("OPENAI_API_KEY", "test")
    assert main(["test", "--json", str(project.toml)]) == 2
    document = json.loads(capsys.readouterr().out)
    assert document["stopped_by"] == "skipped_gate"
    messages = [mistake["message"] for mistake in document["mistakes"]]
    assert any("skipped its gate, so the test stopped" in message for message in messages)


def test_every_tool_a_reply_calls_is_read_on_both_openai_apis_and_anthropic() -> None:
    openai, anthropic = built_in().get("openai"), built_in().get("anthropic")
    calls = [{"function": {"name": "a"}}, {"function": {"name": "b"}}]
    chat = {"choices": [{"message": {"tool_calls": calls}}]}
    responses = {"output": [{"type": "message"}, {"type": "function_call", "name": "c"}]}
    messages = {"content": [{"type": "text"}, {"type": "tool_use", "name": "d"}]}
    assert openai.called_tools(Reply(chat)) == ["a", "b"]
    assert openai.called_tools(Reply(responses)) == ["c"]
    assert anthropic.called_tools(Reply(messages)) == ["d"]


# Which copies are found when the module that holds the tool is imported.


@pytest.fixture
def lines() -> Iterator[Lines]:
    yield Lines()
    state.install(None)


@pytest.fixture
def load_shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LoadShop]:
    """Write a module named shop, list one of its functions as a tool and import it."""
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))

    def load(source: str, tool: str = "refund_order") -> types.ModuleType:
        (tmp_path / "shop.py").write_text(source)
        tool_gate.install([f"shop:{tool}"])
        return importlib.import_module("shop")

    yield load
    for name in ("shop", "shop_user", "shop_lazy"):
        sys.modules.pop(name, None)


REFUND = '''
def refund_order(order_id: str) -> str:
    """Refund an order."""
    return "refunded"
'''


@pytest.mark.parametrize(
    ("container", "place"),
    [
        ("('x', refund_order)", "TOOLS[1]"),
        ("{refund_order}", "TOOLS (as an item)"),
        ("frozenset([refund_order])", "TOOLS (as an item)"),
        ("{'orders': [refund_order]}", "TOOLS['orders'][0]"),
        ("OrderedDict(refund=refund_order)", "TOOLS['refund']"),
    ],
)
def test_each_plain_container_that_holds_the_function_stops_the_import(
    lines: Lines, load_shop: LoadShop, container: str, place: str
) -> None:
    install(lines, real=["tool:*"])
    with pytest.raises(tool_gate.ListedToolMissing) as caught:
        load_shop(f"from collections import OrderedDict\n{REFUND}\nTOOLS = {container}\n")
    assert f"but shop.{place} holds the function itself" in str(caught.value)
    [line] = lines.lines
    assert (line["call"], line["action"]) == ("tool:refund_order", "refused")
    assert line["reason"] == "held"


@pytest.mark.parametrize(
    "wrapper", ["functools.cache(function)", "lambda order_id: function(order_id)"]
)
def test_a_registry_that_keeps_the_function_its_decorator_wraps_stops_the_import(
    lines: Lines, load_shop: LoadShop, wrapper: str
) -> None:
    source = f"""
import functools

REGISTRY = {{}}


def register(function):
    REGISTRY[function.__name__] = function
    return {wrapper}


@register{REFUND}"""
    install(lines, real=["tool:*"])
    with pytest.raises(tool_gate.ListedToolMissing) as caught:
        load_shop(source)
    assert "REGISTRY['refund_order'] holds the function its decorator wraps" in str(caught.value)


def test_a_method_kept_in_a_table_stops_the_import_with_the_methods_fix(
    lines: Lines, load_shop: LoadShop
) -> None:
    source = """
class Toolkit:
    def refund_order(self, order_id):
        return "refunded"


TABLE = {"refund_order": Toolkit.refund_order}
"""
    install(lines, real=["tool:*"])
    with pytest.raises(tool_gate.ListedToolMissing) as caught:
        load_shop(source, "Toolkit.refund_order")
    message = str(caught.value)
    assert "shop:Toolkit.refund_order is listed under [agent] tools, but " in message
    assert "shop.TABLE['refund_order'] holds the function itself" in message
    assert "getattr(toolkit, name)(...)" in message


def test_a_service_with_a_held_tool_is_marked_broken_and_keeps_its_gates(
    load_shop: LoadShop,
) -> None:
    service = state.ProcessState(service=True)
    service.listening = True
    stops: list[str] = []
    service.stop = stops.append
    state.install(None)
    state.install_process(service)
    try:
        shop = load_shop(REFUND + "TOOLS = [refund_order]\n")
    finally:
        state.install_process(None)
    assert stops == []
    assert "TOOLS[0] holds the function itself" in str(service.broken)
    assert tool_gate.is_gate(shop.refund_order)


FRAMEWORK_TOOLS = f"""
from agents import function_tool
from fastmcp import FastMCP
from langchain_core.tools import StructuredTool, tool
from mcp.server.mcpserver import MCPServer

{REFUND}
TOOLS = [
    function_tool(refund_order),
    tool(refund_order),
    StructuredTool.from_function(refund_order),
]
FASTMCP = FastMCP("shop")
FASTMCP.tool(refund_order)
MCP = MCPServer("shop")
MCP.tool()(refund_order)
"""

NOT_CONTAINERS = f"""
import functools

{REFUND}

def keep(tool=refund_order):
    return lambda: tool


class Holder:
    on_the_class = refund_order

    def __init__(self):
        self.on_the_object = refund_order


ALIAS = refund_order
CLOSURE = keep()
PARTIALS = [functools.partial(refund_order, "1")]
HOLDER = Holder()
NAMES = {{refund_order: "refund"}}  # code looks a key up and never calls it
"""


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            FRAMEWORK_TOOLS,
            # LangChain itself uses a function that Python 3.14 deprecates.
            marks=pytest.mark.filterwarnings(
                "ignore:'asyncio.iscoroutinefunction' is deprecated:DeprecationWarning"
            ),
            id="framework tools",
        ),
        pytest.param(NOT_CONTAINERS, id="not containers"),
        pytest.param(f"import functools\n\n\n@functools.cache{REFUND}", id="cached function"),
    ],
)
def test_a_framework_or_a_holder_that_is_no_container_never_stops_the_import(
    lines: Lines, load_shop: LoadShop, source: str
) -> None:
    install(lines, real=["tool:*"])
    assert tool_gate.is_gate(load_shop(source).refund_order)
    assert lines.lines == []


def test_a_container_filled_from_the_module_attribute_after_the_swap_holds_the_gate(
    lines: Lines, load_shop: LoadShop, tmp_path: Path
) -> None:
    install(lines, [Mock("tool:refund_order", "mocked", None)])
    load_shop(REFUND)
    (tmp_path / "shop_user.py").write_text(
        "from shop import refund_order\n\nTOOLS = [refund_order]\n"
    )
    user = importlib.import_module("shop_user")
    assert user.TOOLS[0]("1234") == "mocked"
    assert [line["action"] for line in lines.lines] == ["mock"]


def test_a_lazy_module_is_never_loaded_by_the_scan(
    lines: Lines, load_shop: LoadShop, tmp_path: Path
) -> None:
    """A lazy module runs its code when any of its attributes is read."""
    (tmp_path / "shop_lazy.py").write_text("raise ImportError('a dependency is missing')\n")
    spec = importlib.util.find_spec("shop_lazy")
    assert spec is not None and spec.loader is not None
    spec.loader = importlib.util.LazyLoader(spec.loader)
    lazy = importlib.util.module_from_spec(spec)
    sys.modules["shop_lazy"] = lazy
    spec.loader.exec_module(lazy)

    install(lines, real=["tool:*"])
    assert tool_gate.is_gate(load_shop(REFUND).refund_order)
    with pytest.raises(ImportError, match="a dependency is missing"):
        _ = lazy.anything
