"""Tests of returns_from, which names the team's own function that builds a mock's value."""

import inspect
import json
import sys
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path

import jsonschema
import pytest

from conftest import OK, ROW_FAILED, Project
from scrimmage import config, plan, state, tool_gate
from scrimmage.config import Mock
from scrimmage.errors import ScrimmageMockError, ScrimmageRefused
from scrimmage.plan import Plan

PDF = b"%PDF-1.7"
# No hash, process id or time in a record line can contain this word by chance.
SECRET = "card-number-on-file"

INVOICE_AGENT = """
from pathlib import Path


def get_invoice(invoice_id: str) -> bytes:
    Path(__file__).parent.parent.joinpath("tool-ran").write_text(invoice_id)
    return b"real"


def answer(question: str) -> str:
    return "a PDF" if get_invoice("INV-7").startswith(b"%PDF") else "no invoice"
"""
INVOICE_TEST = """[agent]
function     = "acme.invoices:answer"
tools        = ["acme.invoices:get_invoice"]
real         = ["tool:get_invoice"]
max_cost_usd = "none"

[[test]]
name     = "invoice"
question = "Send me invoice INV-7"
expect   = ["PDF"]
"""
INVOICE_MOCK = """
[[test.mock]]
call         = "tool:get_invoice"
returns_from = "acme.mock_values:invoice_pdf"
"""


# Functions a team could name in returns_from


def make_pdf() -> bytearray:
    return bytearray(PDF)


def raise_error() -> bytes:
    raise ValueError(f"{SECRET} is not valid")


def exit_program() -> bytes:
    raise SystemExit(f"{SECRET} is not valid")


async def make_pdf_async() -> bytes:
    return PDF


returned_coroutines: list[Coroutine[object, object, bytes]] = []


def return_a_coroutine() -> object:
    returned_coroutines.append(make_pdf_async())
    return returned_coroutines[-1]


class Lines:
    """Keeps the record lines of a run in a list."""

    def __init__(self) -> None:
        self.lines: list[dict[str, object]] = []

    def put(self, line: dict[str, object], *, keep: bool = False) -> bool:
        self.lines.append(line)
        return True


@pytest.fixture
def lines() -> Iterator[Lines]:
    yield Lines()
    state.install(None)


def get_invoice(invoice_id: str) -> bytes:
    raise AssertionError(f"the real tool ran for {invoice_id}")


def mocked_tool(
    lines: Lines, function: str, allowed: str = __name__, args: dict[str, object] | None = None
) -> Callable[[str], object]:
    """Start a run with one mock and return the tool as the agent calls it."""
    mock = Mock("tool:get_invoice", None, None, args=args, returns_from=function)
    run_plan = Plan("run-1", "invoice", "baseline", (mock,), (), (), (), 60)
    state.install(state.RunState(run_plan, lines, [f"{allowed}."]))
    return tool_gate.gate(get_invoice, "get_invoice")


@pytest.mark.slow
def test_a_bytes_tool_is_mocked_by_its_function(project: Project) -> None:
    (project.root / "acme" / "invoices.py").write_text(INVOICE_AGENT)
    real_tool_ran = project.root / "tool-ran"

    project.toml.write_text(INVOICE_TEST + INVOICE_MOCK)
    result = project.test()
    assert result.code == OK
    assert not real_tool_ran.exists()

    # Without the mock the same tool runs for real.
    project.toml.write_text(INVOICE_TEST)
    assert project.test().code == ROW_FAILED
    assert real_tool_ran.exists()


def test_every_call_with_the_named_arguments_gets_a_new_value(lines: Lines) -> None:
    tool = mocked_tool(lines, f"{__name__}:make_pdf", args={"invoice_id": "INV-7"})
    first = tool("INV-7")
    assert isinstance(first, bytearray)
    first.extend(b" changed by the agent")
    assert tool("INV-7") == PDF
    with pytest.raises(ScrimmageRefused):
        tool("INV-8")
    assert [line["action"] for line in lines.lines] == ["mock", "mock", "refused"]


@pytest.mark.parametrize(
    ("function", "error"), [(raise_error, "ValueError"), (exit_program, "SystemExit")]
)
def test_a_factory_that_raises_is_a_mistake_naming_it_and_not_its_message(
    lines: Lines, function: Callable[[], object], error: str
) -> None:
    path = f"{__name__}:{function.__name__}"
    with pytest.raises(ScrimmageMockError) as caught:
        mocked_tool(lines, path)("INV-7")
    message = f"returns_from {path} raised {error}"
    assert str(caught.value) == message
    assert lines.lines[0]["mistake"] == message
    # The function's own error holds the secret, so nothing may lead to it.
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    # Even a cut-off piece of the message counts as a leak.
    assert SECRET.split("-")[0] not in json.dumps(lines.lines)


@pytest.mark.parametrize(
    ("function", "ending"),
    [(make_pdf_async, ""), (return_a_coroutine, ": it returned an awaitable")],
)
def test_an_async_function_is_a_mistake(
    lines: Lines, function: Callable[[], object], ending: str
) -> None:
    returned_coroutines.clear()
    path = f"{__name__}:{function.__name__}"
    with pytest.raises(ScrimmageMockError) as caught:
        mocked_tool(lines, path)("INV-7")
    message = f"returns_from {path} must be a plain function, not async{ending}"
    assert str(caught.value) == message
    assert lines.lines[0]["mistake"] == message
    # A coroutine left open would print a warning in the agent's output.
    for coroutine in returned_coroutines:
        assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CLOSED


def test_the_plan_for_a_mock_with_a_function_fits_the_public_schema(tmp_path: Path) -> None:
    path = tmp_path / "scrimmage.toml"
    path.write_text(INVOICE_TEST + INVOICE_MOCK)
    settings = config.load(path)
    (row,) = plan.rows(settings)
    sent = plan.plan_for(settings, row, "run-1").to_json()
    schema = Path(config.__file__).parent / "schemas" / "plan.v1.json"
    jsonschema.Draft202012Validator(json.loads(schema.read_text())).validate(sent)


def test_a_factory_outside_the_allowed_imports_is_never_imported(
    lines: Lines, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = "module_outside_the_agent"
    (tmp_path / f"{module}.py").write_text("def make():\n    return b'%PDF'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(ScrimmageMockError) as caught:
        mocked_tool(lines, f"{module}:make", allowed="acme")("INV-7")
    assert str(caught.value) == (
        f"returns_from {module}:make is outside SCRIMMAGE_ALLOW_IMPORTS (acme.), so it is not "
        "imported"
    )
    assert module not in sys.modules

    # Once its package is allowed, the same module is imported.
    assert mocked_tool(lines, f"{module}:make", allowed=module)("INV-7") == b"%PDF"
    monkeypatch.delitem(sys.modules, module)
