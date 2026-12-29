"""Tests of tools that are methods on a class, listed as module:Class.method."""

import asyncio
import functools
import json
import types
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import config_cases
from conftest import ACME, Project
from fakes.openai_server import FakeOpenAI
from scrimmage import config, state, tool_gate
from scrimmage.config import Fault, Mock
from scrimmage.errors import ConfigError, ScrimmageRefused
from test_tool_gate import Lines, install


@dataclass
class Stock:
    sku: str
    count: int


def logged(method: Callable[..., str]) -> Callable[..., str]:
    """A decorator of the team's own."""

    @functools.wraps(method)
    def wrapper(self: Any, order_id: str) -> str:
        self.calls.append("decorator")
        return method(self, order_id)

    return wrapper


class FrozenType(type):
    def __setattr__(cls, name: str, value: object) -> None:
        raise TypeError("frozen class")


@pytest.fixture
def shop() -> types.ModuleType:
    """A module with new classes for each test, as a gate changes the class it is set on."""

    class Orders:
        limit = 10

        def __init__(self) -> None:
            self.database = "s3cret"
            self.calls: list[str] = []
            self.helper = lambda: "set in __init__"

        def get(self, order_id: str) -> str:
            self.calls.append("get")
            return f"real {order_id}"

        fetch = get

        @logged
        def cancel(self, order_id: str) -> str:
            return f"real {order_id}"

        def get_stock(self, sku: str) -> Stock:
            return Stock(sku, 1)

        def star(*args: Any) -> str:
            return f"real {args[1:]}"

        @staticmethod
        def check(sku: str) -> str:
            return f"real {sku}"

        @classmethod
        def refund(cls, order_id: str) -> str:
            return f"real refund by {cls.__name__}"

        async def get_async(self, order_id: str) -> str:
            return f"real {order_id}"

        @staticmethod
        async def check_async(sku: str) -> str:
            return f"real {sku}"

        @classmethod
        async def refund_async(cls, order_id: str) -> str:
            return f"real refund by {cls.__name__}"

        @property
        def status(self) -> str:
            return "open"

        @functools.lru_cache  # noqa: B019 - each test makes new classes
        def cached(self, order_id: str) -> str:
            return order_id

        class Nested:
            pass

    class StoreOrders(Orders):
        pass

    class Carts:
        def fetch(self, cart_id: str) -> str:
            return f"real {cart_id}"

        get = fetch

    class Frozen(metaclass=FrozenType):
        def get(self, order_id: str) -> str:
            return order_id

    module = types.ModuleType("shop")
    for item in (Orders, StoreOrders, Carts, Frozen, logged):
        setattr(module, item.__name__, item)
    return module


@pytest.fixture
def lines() -> Iterator[Lines]:
    yield Lines()
    state.install(None)


def test_a_method_is_gated_on_instances_made_before_and_after(
    shop: types.ModuleType, lines: Lines
) -> None:
    made_before = shop.Orders()
    install(lines, [Mock("tool:get", "mocked", None)])
    tool_gate.swap(shop, ["Orders.get"])
    made_after = shop.Orders()
    assert made_before.get("1") == "mocked"
    assert made_after.get("1") == "mocked"
    assert [line["call"] for line in lines.lines] == ["tool:get", "tool:get"]


def test_static_and_class_methods_keep_their_kind(shop: types.ModuleType, lines: Lines) -> None:
    install(lines, real=["tool:*"])
    tool_gate.swap(shop, ["Orders.check", "Orders.refund"])
    assert shop.Orders.check("A") == "real A"
    assert shop.Orders().check("A") == "real A"
    assert shop.StoreOrders.refund("1") == "real refund by StoreOrders"
    assert [line["args"] for line in lines.lines] == [
        state.content({"sku": "A"}),
        state.content({"sku": "A"}),
        state.content({"order_id": "1"}),
    ]


def test_async_methods_can_be_mocked_or_run_for_real(shop: types.ModuleType, lines: Lines) -> None:
    async def call_each() -> list[str]:
        return [
            await shop.Orders().get_async("1"),
            await shop.Orders.check_async("A"),
            await shop.StoreOrders.refund_async("1"),
        ]

    names = ["get_async", "check_async", "refund_async"]
    tool_gate.swap(shop, [f"Orders.{name}" for name in names])
    install(lines, [Mock(f"tool:{name}", "mocked", None) for name in names])
    assert asyncio.run(call_each()) == ["mocked", "mocked", "mocked"]
    install(lines, real=["tool:*"])
    assert asyncio.run(call_each()) == ["real 1", "real A", "real refund by StoreOrders"]


def test_a_method_can_be_mocked_faulted_or_refused(shop: types.ModuleType, lines: Lines) -> None:
    tool_gate.swap(shop, ["Orders.get", "Orders.get_stock"])
    orders = shop.Orders()
    stock_mock = Mock("tool:get_stock", {"sku": "SKU-42", "count": 12}, None)
    install(lines, [stock_mock], [Fault("tool:get", "error", "always")])
    assert orders.get_stock("SKU-42") == Stock("SKU-42", 12)
    with pytest.raises(RuntimeError, match="get failed"):
        orders.get("1")

    install(lines)
    with pytest.raises(ScrimmageRefused, match="neither mocked by this test nor listed"):
        orders.get("1")
    assert orders.calls == []  # the real method never ran


def test_the_object_a_method_is_called_on_is_never_recorded(
    shop: types.ModuleType, lines: Lines
) -> None:
    install(lines, real=["tool:*"])
    tool_gate.swap(shop, ["Orders.get", "Orders.star", "Orders.refund"])
    orders = shop.Orders()
    orders.get("1")
    shop.Orders.get(orders, "1")
    shop.Orders.get(self=orders, order_id="1")
    orders.refund("1")
    orders.star("a", "b")
    with pytest.raises(TypeError):
        orders.get("1", "extra", more=2)
    assert [line["args"] for line in lines.lines] == [
        state.content({"order_id": "1"}),
        state.content({"order_id": "1"}),
        state.content({"order_id": "1"}),
        state.content({"order_id": "1"}),
        state.content({"args": ["a", "b"]}),
        state.content({"args": ["1", "extra"], "kwargs": {"more": 2}}),
    ]
    text = json.dumps(lines.lines)
    assert "s3cret" not in text
    assert "object at 0x" not in text
    assert "<class" not in text


def test_a_method_listed_on_a_subclass_is_not_gated_on_its_base(
    shop: types.ModuleType, lines: Lines
) -> None:
    install(lines, [Mock("tool:get", "mocked", None)])
    tool_gate.swap(shop, ["StoreOrders.get"])
    assert shop.StoreOrders().get("1") == "mocked"
    assert shop.StoreOrders().fetch("1") == "mocked"  # fetch is another name for get
    assert shop.Orders().get("1") == "real 1"
    assert shop.Orders().fetch("1") == "real 1"
    assert len(lines.lines) == 2


@pytest.mark.parametrize(
    "tools",
    [["Orders.cancel", "StoreOrders.cancel"], ["StoreOrders.cancel", "Orders.cancel"]],
    ids=["base first", "subclass first"],
)
def test_a_decorated_method_listed_on_a_base_and_a_subclass_keeps_each_name(
    shop: types.ModuleType, lines: Lines, tools: list[str]
) -> None:
    install(lines, real=["tool:*"])
    renamed = {"shop:StoreOrders.cancel": "store_cancel"}
    tool_gate.swap(shop, tools, renamed)
    tool_gate.swap(shop, tools, renamed)  # a second swap adds no second gate
    store = shop.StoreOrders()
    assert store.cancel("1") == "real 1"
    assert store.calls == ["decorator"]
    assert shop.Orders().cancel("1") == "real 1"
    assert [line["call"] for line in lines.lines] == ["tool:store_cancel", "tool:cancel"]


def test_an_alias_is_gated_even_if_another_class_lists_a_tool_of_that_name(
    shop: types.ModuleType, lines: Lines
) -> None:
    install(lines, [Mock("tool:fetch", "cart", None), Mock("tool:get", "order", None)])
    tool_gate.swap(shop, ["Carts.fetch", "Orders.get"])
    assert shop.Carts().get("1") == "cart"
    assert shop.Orders().fetch("1") == "order"


def test_an_alias_listed_under_its_own_name_keeps_that_name(
    shop: types.ModuleType, lines: Lines
) -> None:
    install(lines, [Mock("tool:get", "from get", None), Mock("tool:fetch", "from fetch", None)])
    tool_gate.swap(shop, ["Orders.get", "Orders.fetch"])
    assert shop.Orders().get("1") == "from get"
    assert shop.Orders().fetch("1") == "from fetch"


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("Orders.status", "it is a property, so it cannot be gated as a tool"),
        ("Orders.Nested", "it is a nested class, so it cannot be gated as a tool"),
        ("Orders.helper", "Orders has no method helper; an attribute set in __init__ cannot be"),
        ("Missing.get", "its module has no such class"),
        ("logged.get", "shop:logged is not a class"),
        ("Frozen.get", "does not let Scrimmage set the gate on it: frozen class"),
    ],
)
def test_a_name_that_cannot_be_gated_stops_the_run_with_the_reason(
    shop: types.ModuleType, lines: Lines, name: str, message: str
) -> None:
    install(lines, real=["tool:*"])
    with pytest.raises(tool_gate.ListedToolMissing, match=message):
        tool_gate.swap(shop, [name])
    assert lines.lines[0]["action"] == "refused"
    assert message in str(lines.lines[0]["mistake"])


def test_a_cached_method_is_refused_as_not_a_method(shop: types.ModuleType, lines: Lines) -> None:
    install(lines)
    with pytest.raises(tool_gate.ListedToolMissing, match="it is not a method"):
        tool_gate.swap(shop, ["Orders.cached"])


def test_a_class_listed_as_a_tool_is_refused_with_the_form_to_use(
    shop: types.ModuleType, lines: Lines
) -> None:
    install(lines, real=["tool:*"])
    with pytest.raises(tool_gate.ListedToolMissing) as error:
        tool_gate.swap(shop, ["Orders"])
    assert "it is a class" in str(error.value)
    assert "shop:Orders.method" in str(error.value)
    [line] = lines.lines
    assert (line["call"], line["action"]) == ("tool:Orders", "refused")
    assert line["by_config"] is True  # the test's setup caused it, not the agent


def test_an_agents_call_to_an_unlisted_tool_is_not_blamed_on_the_setup(lines: Lines) -> None:
    install(lines)
    with pytest.raises(ScrimmageRefused):
        tool_gate.gate(lambda: "real", "plain")()
    assert lines.lines[0]["action"] == "refused"
    assert "by_config" not in lines.lines[0]


def test_a_missing_class_in_a_file_imported_under_another_name_is_left_alone() -> None:
    tool_gate.swap(types.ModuleType("tools"), ["Missing.get"], listed="shop.tools")


def test_the_model_sees_a_methods_own_name_unless_it_is_renamed(tmp_path: Path) -> None:
    tools = '"shop:Orders.get", {path = "shop:Orders.check", name = "inventory"}, "shop:track"'
    path = tmp_path / "scrimmage.toml"
    path.write_text(config_cases.agent(f"tools = [{tools}]\n"))
    agent = config.load(path).agent
    assert agent.tools == ("shop:Orders.get", "shop:Orders.check", "shop:track")
    assert agent.tool_names() == ["get", "inventory", "track"]


def test_two_tools_with_the_same_name_are_rejected_when_the_file_is_read(tmp_path: Path) -> None:
    path = tmp_path / "scrimmage.toml"
    path.write_text(config_cases.agent('tools = ["shop:Orders.get", "shop:Carts.get"]\n'))
    with pytest.raises(ConfigError, match="two tools are named 'get'"):
        config.load(path)


@pytest.mark.slow
def test_an_agent_with_methods_as_tools_runs_and_its_secret_is_not_recorded(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    project.edit('function = "acme.agent:answer"', 'function = "acme.toolkit:answer"\nruns = 2')
    project.edit("acme.tools:", "acme.toolkit:StoreTools.")
    result = project.test(fake_openai(ACME))
    assert result.code == 0, result.out
    runs = result.records()
    assert len(runs) == 4  # two baseline runs and two fault runs
    calls = [line for run in runs for line in run if line.get("kind") == "tool"]
    assert {line["call"] for line in calls} == {"tool:get_order", "tool:get_stock"}
    assert {line["action"] for line in calls} == {"mock", "fault"}
    errors = [line["error"] for line in calls if line["action"] == "fault"]
    assert errors == ["TimeoutError: get_order timed out"] * 2
    for path in (result.root / "scrimmage-runs").glob("*/*.jsonl"):
        assert "s3cret" not in path.read_text()
