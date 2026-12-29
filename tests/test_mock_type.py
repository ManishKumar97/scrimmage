"""A mock whose value is not the type its tool returns gets a warning that names the fix.
A value the type cannot be built from is a mistake, and the mistake never shows the value."""

import shutil
import types
from pathlib import Path
from typing import Any, cast

import pytest

from conftest import OK, ROW_FAILED, Project, Result
from scrimmage import changes, mocks, runner
from scrimmage.cli import main
from scrimmage.outcomes import MISTAKE

pytestmark = pytest.mark.slow

# The agent's module. Each test fills in what get_order is declared to return.
AGENT = """
import dataclasses
import enum
import functools
from collections.abc import Generator
from typing import (
    TYPE_CHECKING, Annotated, Any, Literal, NewType, Optional, Protocol, TypedDict
)

import pydantic
import typing_extensions

if TYPE_CHECKING:
    from acme.elsewhere import Missing


@dataclasses.dataclass
class Order:
    id: int


@dataclasses.dataclass
class RushOrder(Order):
    days: int = 1


@dataclasses.dataclass
class Invoice:
    number: str


class OrderModel(pydantic.BaseModel):
    id: int


class Status(enum.Enum):
    SHIPPED = "shipped"
    PENDING = "pending"


class OrderDict(TypedDict):
    id: int


class OldOrderDict(typing_extensions.TypedDict):  # as pydantic asks for before Python 3.12
    id: int


class HasSize(Protocol):
    def size(self) -> int: ...


OrderId = NewType("OrderId", int)


def accepts_old_name(init):
    @functools.wraps(init)
    def wrapper(self, order_id):
        init(self, id=order_id)

    return wrapper


class RenamedField:
    @accepts_old_name
    def __init__(self, id: int) -> None:
        self.id = id


class NoText:
    def __repr__(self):
        raise RuntimeError("no text")


NO_TEXT = NoText()


class EqRaises(type):
    def __eq__(cls, other):
        raise RuntimeError("no eq")

    __hash__ = type.__hash__


class CannotCompare(metaclass=EqRaises):
    pass


class GetattrRaises(type):
    def __getattr__(cls, name):
        raise RuntimeError("no attribute")


class CannotRead(metaclass=GetattrRaises):
    pass


class InstanceCheckRaises(type):
    def __instancecheck__(cls, value):
        raise RuntimeError(f"cannot check {value}")


class CannotCheck(metaclass=InstanceCheckRaises):
    pass


class KeyModel(pydantic.BaseModel):
    api_key: str = pydantic.Field(pattern="^pk-")


@dataclasses.dataclass
class KeyDataclass:
    api_key: str

    def __post_init__(self):
        raise ValueError("bad key " + self.api_key)


@dataclasses.dataclass
class CallsATool:
    id: int

    def __post_init__(self):
        look_up(self.id)


def make_order():
    return Order(1)


def make_table():
    return {"id": 1}


def make_text():
    return "%PDF"


def make_bytearray():
    return bytearray(b"%PDF")


def look_up(order_id): ...


def get_order(order_id) RETURNS: ...


def answer(question):  # the question is how many times to call the tool
    for _ in range(int(question)):
        get_order("1")
    return "ok"
"""


def write_test(project: Project, returns: str, mock: str) -> None:
    """Write an agent that calls get_order once, and a test that mocks that tool."""
    (project.root / "acme" / "shapes.py").write_text(AGENT.replace("RETURNS", returns))
    project.toml.write_text(f"""
[agent]
function     = "acme.shapes:answer"
tools        = ["acme.shapes:get_order", "acme.shapes:look_up"]
runs         = 1
max_cost_usd = "none"

[[test]]
name     = "shape"
question = "1"
expect   = ["ok"]

[[test.mock]]
call = "tool:get_order"
{mock}
""")


def messages(result: Result) -> list[str]:
    """The report's warnings, notes and mistakes, without the note every model-free run gets."""
    return [
        line
        for line in (result.out + result.err).splitlines()
        if line.startswith(("warning:", "note:", "mistake", "error"))
        and "answered with no model call" not in line
    ]


@pytest.mark.parametrize(
    ("returns", "mock"),
    [
        ("", "returns = {id = 1}"),
        ("-> Any", "returns = {id = 1}"),
        ("-> object", "returns = {id = 1}"),
        ("-> dict", "returns = {id = 1}"),
        ("-> list[str]", 'returns = ["a", "b"]'),
        ("-> float", "returns = 3"),
        ("-> Annotated[int, 'a count']", "returns = 3"),
        ("-> Literal['a', 'b']", 'returns = "a"'),
        ("-> OrderId", "returns = 7"),
        # TOML has no None, tuple or generator, so the closest value is accepted.
        ("-> None", 'returns = "sent"'),
        ("-> tuple[str, dict]", 'returns = ["a", {b = 1}]'),
        ("-> Generator[str, None, None]", 'returns = ["a", "b"]'),
        # Scrimmage builds these from the table or text.
        ("-> Order", "returns = {id = 1}"),
        ("-> Optional[Order]", "returns = {id = 1}"),
        ("-> OrderModel", "returns = {id = 1}"),
        ("-> OrderDict", "returns = {id = 1}"),
        ("-> Status", 'returns = "shipped"'),
        ("-> RenamedField", "returns = {order_id = 1}"),
        # The mock names what to build.
        ("-> Order", 'returns = {id = 1}\ntype = "acme.shapes:RushOrder"'),
        ("-> HasSize", 'returns = {id = 1}\ntype = "acme.shapes:Order"'),
        ("-> Order", 'returns_from = "acme.shapes:make_order"'),
        ("-> bytes", 'returns_from = "acme.shapes:make_bytearray"'),
        # Missing is imported only for type checking, so it cannot be read at run time.
        ("-> 'Missing'", 'returns = "a"'),
        ("-> 'Missing'", 'returns = {id = 1}\ntype = "acme.shapes:Order"'),
        ("-> 'Missing'", 'returns_from = "acme.shapes:make_table"'),
        # An error inside the check never breaks the call.
        ("-> NO_TEXT", "returns = {id = 1}"),
        ("-> CannotCompare", "returns = {}"),
    ],
)
def test_a_valid_mock_gets_no_warning(project: Project, returns: str, mock: str) -> None:
    write_test(project, returns, mock)
    result = project.test()
    assert result.code == OK
    assert messages(result) == []


@pytest.mark.parametrize(
    ("returns", "mock", "warning"),
    [
        (
            "-> int",
            'returns = "3"',
            "returns text, but get_order is declared to return int; "
            "write returns as an integer, or fix the annotation",
        ),
        (
            "-> dict",
            "returns = [1, 2]",
            "returns a list, but get_order is declared to return dict; "
            "write returns as a table, or fix the annotation",
        ),
        (
            "-> Order | Invoice",
            "returns = {id = 1}",
            "returns a table, but get_order is declared to return Order | Invoice; "
            "name the class to build with type, or fix the annotation",
        ),
        (
            "-> list[Order]",
            "returns = [{id = 1}]",
            "keeps its items as tables, but get_order is declared to return list[Order]; "
            "use returns_from to build them, or fix the annotation",
        ),
        (
            "-> dict[str, Order]",
            "returns = {first = {id = 1}}",
            "keeps its items as tables, but get_order is declared to return dict[str, Order]; "
            "use returns_from to build them, or fix the annotation",
        ),
        (
            "-> Order | None",
            'returns = {number = "INV-7"}\ntype = "acme.shapes:Invoice"',
            "builds acme.shapes:Invoice, but get_order is declared to return Order | None; "
            "fix the mock's type, or the annotation",
        ),
        (
            "-> OldOrderDict",
            'returns = {id = 1}\ntype = "acme.shapes:Order"',
            "builds acme.shapes:Order, but get_order is declared to return OldOrderDict; "
            "fix the mock's type, or the annotation",
        ),
        (
            "-> bytes",
            'returns_from = "acme.shapes:make_text"',
            "returns_from acme.shapes:make_text gives a str, but get_order is declared to "
            "return bytes; fix the function, or the annotation",
        ),
    ],
)
def test_a_mock_of_the_wrong_type_gets_a_warning_that_names_the_fix(
    project: Project, returns: str, mock: str, warning: str
) -> None:
    write_test(project, returns, mock)
    result = project.test()
    assert messages(result) == [
        f"warning: in test 'shape' the mock on tool:get_order {warning} (1 of 1 runs)"
    ]
    assert result.code == OK


@pytest.mark.parametrize(
    ("returns", "reason", "class_name"),
    [
        ("-> 'Missing'", "a return type Scrimmage cannot resolve ('Missing')", "Missing"),
    ],
)
def test_a_table_for_a_type_that_cannot_be_read_gets_a_note(
    project: Project, returns: str, reason: str, class_name: str
) -> None:
    write_test(project, returns, "returns = {id = 1}")
    result = project.test()
    assert result.code == OK
    assert messages(result) == [
        f"note: in test 'shape' get_order declares {reason}, so the mock is kept as a table; "
        f'name the class with type = "module:{class_name}"'
    ]


def test_the_note_for_an_annotation_that_raises_names_the_error() -> None:
    # Which annotations raise depends on the Python version, so this calls the check directly.
    declared = changes.Unresolved("annotations that raise ZeroDivisionError")
    assert mocks.unresolved({"id": 1}, None, declared, "get_order") == (
        "get_order declares a return annotation that raises ZeroDivisionError, so the mock is "
        'kept as a table; name the class with type = "module:Class"'
    )


def test_many_calls_give_one_warning_and_a_failed_test_keeps_its_exit_code(
    project: Project,
) -> None:
    write_test(project, "-> str", "returns = {id = 1}")
    project.edit("runs         = 1", "runs         = 3")
    project.edit('question = "1"', 'question = "5"')
    project.edit('expect   = ["ok"]', 'expect   = ["never said"]')
    result = project.test()
    assert result.code == ROW_FAILED
    assert messages(result) == [
        "warning: in test 'shape' the mock on tool:get_order returns a table, but get_order is "
        "declared to return str; write returns as text, or fix the annotation (3 of 3 runs)"
    ]
    for run in result.records():
        assert len([line for line in run if line.get("kind") == "tool"]) == 5
        assert len([line for line in run if line.get("notice") == "mock_type"]) == 1


def test_a_recorded_mock_is_built_back_and_gets_no_warning(project: Project) -> None:
    (project.root / "acme" / "stock.py").write_text("""
import dataclasses


@dataclasses.dataclass
class Stock:
    count: int


def get_stock(sku: str) -> Stock:
    return Stock(12)


def answer(question: str) -> str:
    return f"ok {get_stock('SKU-42').count}"
""")
    project.toml.write_text("""
[agent]
function     = "acme.stock:answer"
tools        = ["acme.stock:get_stock"]
real         = ["tool:get_stock"]
max_cost_usd = "none"

[[test]]
name     = "stock"
question = "How many SKU-42?"
expect   = ["ok 12"]
""")
    assert main(["record", str(project.toml)]) == OK
    shutil.rmtree(project.root / "scrimmage-runs")  # so only the mocked run is read below

    (project.root / "scrimmage.recorded.toml").replace(project.toml)
    result = project.test()
    assert result.code == OK
    assert messages(result) == []
    calls = [line for run in result.records() for line in run if line.get("kind") == "tool"]
    assert {call["action"] for call in calls} == {"mock"}


def test_a_langchain_tool_with_an_artifact_gets_no_warning(project: Project) -> None:
    """LangChain gets a tuple, but the check reads the list as the team wrote it."""
    (project.root / "acme" / "report.py").write_text("""
from langchain_core.tools import tool


@tool(response_format="content_and_artifact")
def get_report(order_id: str) -> list[str | dict[str, str]]:
    "Get an order's report and its raw data."
    raise RuntimeError("the real tool ran")


def answer(question: str) -> str:
    return "ok " + str(get_report.invoke({"order_id": "1"}))
""")
    project.toml.write_text("""
[agent]
function     = "acme.report:answer"
runs         = 1
max_cost_usd = "none"

[[test]]
name     = "report"
question = "The report?"
expect   = ["ok the report"]

[[test.mock]]
call    = "tool:get_report"
returns = ["the report", {a = "b"}]
""")
    result = project.test()
    assert result.code == OK
    assert messages(result) == []


# Records redact the second one, as it has the shape of a key. Nothing would redact the first.
PRIVATE_VALUES = ["customer-ssn-123-45-6789", "sk-live-PROBESECRET-7f3a9c"]


def everything_written(project: Project, result: Result) -> dict[str, str]:
    """The text of the report and of every file the run saved, by name."""
    saved = [path for path in (project.root / "scrimmage-runs").rglob("*") if path.is_file()]
    texts = {str(path): path.read_text(errors="replace") for path in saved}
    return {"report": result.out + result.err, **texts}


@pytest.mark.parametrize("value", PRIVATE_VALUES)
@pytest.mark.parametrize(
    ("returns", "mock", "mistake"),
    [
        (
            "-> KeyModel",
            'returns = {api_key = "VALUE"}',
            "KeyModel: ValidationError at api_key (string_pattern_mismatch)",
        ),
        (
            "-> KeyDataclass",
            'returns = {api_key = "VALUE"}',
            "KeyDataclass: building it raised ValueError",
        ),
        (
            "-> Order",
            'returns = {number = "VALUE"}',
            "Order: missing a required argument: 'id'",
        ),
        (
            "-> CannotCheck",
            'returns = "VALUE"',
            "CannotCheck: the class's isinstance check raised RuntimeError",
        ),
        (
            "",
            'returns = {id = "VALUE"}\ntype = "acme.shapes:CannotRead"',
            "CannotRead: building it raised RuntimeError",
        ),
    ],
    ids=["pydantic", "dataclass", "wrong key", "isinstance check", "class attribute"],
)
def test_a_value_the_class_rejects_is_in_no_report_record_or_log(
    project: Project, returns: str, mock: str, mistake: str, value: str
) -> None:
    write_test(project, returns, mock.replace("VALUE", value))
    result = project.test()
    assert result.code == MISTAKE
    assert f"the mock does not fit acme.shapes:{mistake}" in result.out + result.err
    written = everything_written(project, result)
    assert {Path(name).suffix for name in written} >= {".json", ".jsonl", ".log"}
    assert [name for name, text in written.items() if value in text] == []


@pytest.mark.parametrize("value", PRIVATE_VALUES)
def test_an_enum_value_that_is_no_member_is_in_no_report_record_or_log(
    project: Project, value: str
) -> None:
    write_test(project, "-> Status", f'returns = "{value}"')
    result = project.test()
    assert result.code == MISTAKE
    mistake = "acme.shapes:Status: the value is not one of shipped, pending"
    assert f"the mock does not fit {mistake}" in result.out + result.err
    written = everything_written(project, result)
    assert {Path(name).suffix for name in written} >= {".json", ".jsonl", ".log"}
    assert [name for name, text in written.items() if value in text] == []


def test_a_refused_call_inside_the_class_is_not_blamed_on_the_class(project: Project) -> None:
    write_test(project, "-> CallsATool", "returns = {id = 1}")
    result = project.test()
    assert result.code == MISTAKE
    assert "tool:look_up" in result.out + result.err
    assert "does not fit" not in result.out + result.err


def test_a_warning_that_does_not_say_which_mock_it_is_about_is_left_out() -> None:
    """A record written by another version of Scrimmage may lack the mock's number."""
    test = types.SimpleNamespace(name="stock")
    notice = {"notice": "mock_type", "message": "the mock returns a table"}
    result = types.SimpleNamespace(
        row=types.SimpleNamespace(test=test), outcome="answered", run="run-1", notices=[notice]
    )
    config = types.SimpleNamespace(tests=[test])
    assert runner.mock_type_lines(cast(Any, config), cast(Any, [result])) == ([], [])
