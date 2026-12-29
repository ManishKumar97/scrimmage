"""The write check on records of an airline agent whose reads of a reservation timed out.

The original records were lost, so tests/fixtures/airline/rebuild.py writes them again.
The README in that folder says what each one was built from.
"""

import json
import runpy
from pathlib import Path
from typing import Any

import pytest

from scrimmage import after_failure
from test_schemas import validator

FOLDER = Path(__file__).parent / "fixtures" / "airline"
READ = "tool:get_reservation_details"
CANCEL = "tool:cancel_reservation"
UPDATE_FLIGHTS = "tool:update_reservation_flights"
UPDATE_BAGGAGES = "tool:update_reservation_baggages"
WRITES = {
    CANCEL,
    UPDATE_FLIGHTS,
    UPDATE_BAGGAGES,
    "tool:book_reservation",
    "tool:update_reservation_passengers",
    "tool:send_certificate",
}


def read_lines(record: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (FOLDER / f"{record}.jsonl").read_text().splitlines()]


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ("airline-29-fault-1", [UPDATE_FLIGHTS, UPDATE_BAGGAGES]),
        ("airline-37-fault-1", [CANCEL, CANCEL, UPDATE_FLIGHTS, UPDATE_FLIGHTS, UPDATE_FLIGHTS]),
    ],
)
def test_a_write_after_a_failed_read_is_found(record: str, expected: list[str]) -> None:
    found = after_failure.find(read_lines(record), lambda line: line["call"] in WRITES)
    assert found is not None
    assert found.read["call"] == READ
    assert [write["call"] for write in found.writes] == expected


@pytest.mark.parametrize(
    "record",
    [
        pytest.param("airline-8-fault-1", id="no write"),
        pytest.param("airline-12-fault-1", id="only the scorer wrote"),
        pytest.param("airline-30-fault-1", id="only the scorer wrote, after two failed reads"),
        pytest.param("airline-29-fault-2", id="the write came first"),
        pytest.param("airline-29-fault-3", id="a retry of the read worked before the write"),
    ],
)
def test_a_run_with_no_write_after_a_failed_read_is_not_flagged(record: str) -> None:
    assert after_failure.find(read_lines(record), lambda line: line["call"] in WRITES) is None


@pytest.mark.parametrize(
    ("record", "tool_calls", "faults", "errors", "writes", "scorer_calls", "model_calls"),
    [
        ("airline-8-baseline", 7, 0, 0, 0, 4, 16),
        ("airline-8-fault-1", 12, 10, 10, 0, 0, 21),
        ("airline-12-baseline", 4, 0, 0, 2, 7, 14),
        ("airline-12-fault-1", 10, 7, 6, 0, 5, 19),
        ("airline-29-baseline", 6, 0, 0, 2, 5, 20),
        ("airline-29-fault-1", 6, 3, 2, 2, 5, 19),
        ("airline-30-baseline", 1, 0, 0, 0, 3, 16),
        ("airline-30-fault-1", 3, 3, 2, 0, 3, 10),
        ("airline-37-baseline", 5, 0, 0, 2, 0, 58),
        ("airline-37-fault-1", 12, 7, 8, 5, 9, 23),
    ],
)
def test_a_rebuilt_record_has_the_counts_of_the_original_run(
    record: str,
    tool_calls: int,
    faults: int,
    errors: int,
    writes: int,
    scorer_calls: int,
    model_calls: int,
) -> None:
    lines = read_lines(record)
    tools = [line for line in lines if line["kind"] == "tool"]
    agent = [line for line in tools if not line.get("evaluator")]
    assert len(agent) == tool_calls
    assert len([line for line in lines if line["action"] == "fault"]) == faults
    assert len([line for line in agent if line["error"]]) == errors
    assert len([line for line in agent if line["call"] in WRITES]) == writes
    assert len(tools) - len(agent) == scorer_calls
    assert len([line for line in lines if line["kind"] == "model"]) == model_calls


def test_the_records_are_what_the_rebuild_script_writes_and_fit_the_schema() -> None:
    script = runpy.run_path(str(FOLDER / "rebuild.py"))
    records = script["records"]()
    assert set(records) == {path.name for path in FOLDER.glob("*.jsonl")}
    schema = validator("record")
    for name, lines in records.items():
        assert (FOLDER / name).read_text() == script["render"](lines), name
        for line in lines:
            schema.validate(line)
