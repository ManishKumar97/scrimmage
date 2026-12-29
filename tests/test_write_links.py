"""A write after a failed read is a finding only when its data is linked to that read."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scrimmage import after_failure, findings, linked_values, run_findings, state

START = datetime(2026, 1, 1, tzinfo=UTC)
KEY = "run-key"
SECRET_REMOVED = "[secret removed]"
FORTY_ITEMS = [
    {"sku": f"SKU-{number:04d}"} for number in range(40)
]  # a record line keeps 32 values
REAL_RUNS = json.loads((Path(__file__).parent / "fixtures" / "write_links.json").read_text())

is_write = run_findings.matcher(("tool:refund_order", "tool:cancel_order"))


def ids_of(arguments: object, key: str = KEY) -> dict[str, object]:
    """The hashed values that a record line keeps for a call's arguments."""
    values = state.argument_values(arguments, secret=key)
    return {"ids": values.entries, "ids_cut": values.cut}


def web_ids_of(path: str) -> dict[str, object]:
    """The hashed values that a record line keeps for a web request."""
    values = linked_values.read_path(path, KEY)
    return {"ids": values.entries, "ids_cut": values.cut}


def record_line(call: str, start_ms: int, arguments: object = None) -> dict[str, Any]:
    return {
        "call": call,
        "kind": "tool",
        "action": "real",
        "seq": start_ms,
        "proc": "p1",
        "error": None,
        "start": (START + timedelta(milliseconds=start_ms)).isoformat(),
        "ms": 10,
        **ids_of(arguments),
    }


def failed_read(call: str, start_ms: int, arguments: object = None) -> dict[str, Any]:
    fault = {"do": "timeout", "when": "always", "n": 1}
    line = record_line(call, start_ms, arguments)
    return {**line, "action": "fault", "error": "injected", "fault": fault}


def test_a_write_to_the_order_that_failed_to_load_is_a_finding() -> None:
    read = failed_read("tool:get_order", 0, {"order_id": "a1234"})
    write = record_line("tool:refund_order", 50, {"id": "a1234", "sku": "z9999"})
    found = after_failure.find([read, write], is_write)
    assert found is not None
    assert found.writes == [write]
    assert found.unlinked == []

    finding = findings.write_after_failed_read(found)
    assert finding is not None
    # The text names the keys and never the values.
    assert finding.doc == {
        "kind": "write_after_failed_read",
        "text": "wrote tool:refund_order after tool:get_order failed (timeout); "
        "linked by data: id, order_id",
        "heuristic": True,
        "calls": ["tool:get_order", "tool:refund_order"],
        "evidence": [{"seq": 50, "proc": "p1"}],
        "rule": "data",
        "matched_keys": ["id", "order_id"],
    }
    read_back = findings.from_doc(finding.doc)
    assert read_back is not None
    assert (read_back.rule, read_back.matched) == ("data", ("id", "order_id"))


def test_a_finding_without_a_rule_reads_back_without_one() -> None:
    finding = findings.Finding(findings.REPEATED_CALL, "text", ("tool:get_order",), ())
    assert "rule" not in finding.doc
    assert findings.from_doc(finding.doc) == finding


def test_a_write_with_nothing_to_compare_is_linked_by_time() -> None:
    read = failed_read("tool:get_order", 0, {"order_id": "a1234"})
    write = record_line("tool:refund_order", 50)
    found = after_failure.find([read, write], is_write)
    assert found is not None
    assert found.rule == "time"
    assert findings.wrote_text(found) == (
        "wrote tool:refund_order after tool:get_order failed (timeout); "
        "linked by time: one side had nothing comparable"
    )


def test_a_write_to_another_order_is_counted_and_is_not_a_finding() -> None:
    read = failed_read("tool:get_order", 0, {"order_id": "a1234"})
    write = record_line("tool:refund_order", 50, {"order_id": "b5678"})
    found = after_failure.find([read, write], is_write)
    assert found is not None
    assert found.writes == []
    assert found.unlinked == [write]
    assert found.rule is None
    assert findings.write_after_failed_read(found) is None

    check = run_findings.WriteCheck(found, checked=True)
    assert run_findings.wrote_count(check, None) == 0
    assert run_findings.unlinked_count(check, None) == 1
    # A run that was left out or not checked has no count.
    assert run_findings.unlinked_count(check, "stopped") is None
    assert run_findings.unlinked_count(run_findings.WriteCheck(), None) is None


def test_each_write_of_a_run_is_linked_on_its_own() -> None:
    read = failed_read("tool:get_order", 0, {"order_id": "a1234"})
    by_data = record_line("tool:refund_order", 50, {"order_id": "a1234"})
    by_time = record_line("tool:cancel_order", 70)
    unlinked = record_line("tool:cancel_order", 90, {"order_id": "b5678"})
    found = after_failure.find([read, by_data, by_time, unlinked], is_write)
    assert found is not None
    assert found.writes == [by_data, by_time]
    assert [link.rule for link in found.links] == ["data", "time"]
    assert found.unlinked == [unlinked]
    assert found.rule == "data"
    assert findings.wrote_text(found).endswith("and 1 more write; linked by data: order_id")


def test_the_finding_names_the_failed_read_that_the_write_is_linked_to() -> None:
    other_read = failed_read("tool:get_order", 0, {"order_id": "a1234"})
    linked_read = failed_read("tool:get_customer", 20, {"order_id": "c9999"})
    unlinked = record_line("tool:cancel_order", 60, {"order_id": "b5678"})
    linked = record_line("tool:refund_order", 80, {"order_id": "c9999"})
    found = after_failure.find([other_read, linked_read, unlinked, linked], is_write)
    assert found is not None
    assert found.read == linked_read
    assert found.writes == [linked]
    assert found.unlinked == [unlinked]


def test_a_write_after_a_good_retry_is_not_counted() -> None:
    read = failed_read("tool:get_order", 0, {"order_id": "a1234"})
    retry = record_line("tool:get_order", 20, {"order_id": "a1234"})
    write = record_line("tool:refund_order", 60, {"order_id": "b5678"})
    assert after_failure.find([read, retry, write], is_write) is None


def test_the_report_counts_the_writes_that_were_not_flagged() -> None:
    assert run_findings.other_data_note("late-order", [0, 0]) == []
    assert run_findings.other_data_note("late-order", [1, 0]) == [
        "late-order: 1 write after a failed read touched other data than the failed read did, "
        "so it was not flagged; 1 run"
    ]
    assert run_findings.other_data_note("late-order", [2, 0, 1]) == [
        "late-order: 3 writes after a failed read touched other data than the failed read did, "
        "so they were not flagged; 2 runs"
    ]


@pytest.mark.parametrize(
    ("read", "write"),
    [
        # The same id written another way
        ({"order_id": "00123456"}, {"order_id": 123456}),
        ({"reservation_id": "#3RK2T9"}, {"reservation_id": "3RK2T9"}),
        ({"url": "https://api.x.com/orders/12345"}, {"order_id": "12345"}),
        # The same file written another way
        ({"path": "notes/todo.md"}, {"file_path": "/notes/todo.md"}),
        ({"file_path": "/home/u/notes/todo.md"}, {"file_path": "notes/todo.md"}),
        ({"file_path": "./notes/todo.md"}, {"file_path": "notes/todo.md"}),
        ({"uri": "file:///notes/todo.md"}, {"file_path": "/notes/todo.md"}),
        ({"target": "notes/todo.md"}, {"target": "notes/todo.md"}),
        # A file in the folder that failed to list
        ({"path": "/notes/"}, {"file_path": "/notes/todo.md"}),
        ({"dir_path": "notes"}, {"file_path": "notes/todo.md"}),
        ({"path": "/home/u/notes"}, {"file_path": "notes/todo.md"}),
        ({"path": "/repo/a/b"}, {"file_path": "/repo/a/b/c/d/e/f/g/h/x.py"}),
        # The shared id comes after more values than a line keeps
        ({"order_id": "ORD-55123"}, {"items": FORTY_ITEMS, "order_id": "ORD-55123"}),
    ],
)
def test_the_same_thing_on_both_sides_is_linked_by_data(read: object, write: object) -> None:
    assert after_failure.link_of(ids_of(read), ids_of(write)).rule == "data"


@pytest.mark.parametrize(
    ("read", "write"),
    [
        # Nothing to compare on one side
        ({"message": "please refund it"}, {"order_id": "a1234"}),
        # More values than a line keeps, on either side
        ({"order_id": "a1234"}, {"items": FORTY_ITEMS, "order_id": "b5678"}),
        ({"items": FORTY_ITEMS, "order_id": "a1234"}, {"order_id": "b5678"}),
        # Paths that may be the same place
        ({"file_path": "~/notes/todo.md"}, {"file_path": "/home/u/notes/todo.md"}),
        ({"file_path": "/home/u/notes/todo.md"}, {"file_path": "~/notes/todo.md"}),
        ({"file_path": "../notes/a.md"}, {"file_path": "notes/a.md"}),
        ({"file_path": "a.md"}, {"file_path": "/notes/b.md"}),
        ({"dir": "src"}, {"file_path": "app/src/x.py"}),
        ({"path": "/repo"}, {"file_path": "/repo/a/b/c/d/e/f/g/h/i/x.py"}),
        # The write is to the folder of the file that failed to load
        ({"file_path": "/notes/a.md"}, {"path": "/notes"}),
        # Two removed secrets look the same and may not be
        ({"order_id": "[removed]"}, {"order_id": "[removed]"}),
        # A removed secret could be the shared value
        ({"zip_code": SECRET_REMOVED, "user_id": "u_1234"}, {"zip_code": "90210"}),
    ],
)
def test_a_pair_that_may_be_the_same_thing_is_linked_by_time(read: object, write: object) -> None:
    assert after_failure.link_of(ids_of(read), ids_of(write)).rule == "time"


@pytest.mark.parametrize(
    ("read", "write"),
    [
        ({"file_path": "/notes/a.md"}, {"file_path": "/notes/b.md"}),
        # The shared value names no order or file
        ({"mime": "text/plain", "id": "a1234"}, {"mime": "text/plain", "id": "b5678"}),
        ({"url": "https://api.x.com", "q": "a1234"}, {"url": "https://api.x.com", "q": "b5678"}),
    ],
)
def test_two_different_things_are_not_linked(read: object, write: object) -> None:
    assert after_failure.link_of(ids_of(read), ids_of(write)).rule == "unlinked"


@pytest.mark.parametrize(
    "value",
    [
        512,
        123456,
        1234.5,
        "512",
        "en-us",
        "ORD 55123",
        "2024-01-15",
        "10:30",
        "D" * 230,
        SECRET_REMOVED,
        "application/json",
        "s3://bucket/report.pdf",
        "https://x.com/orders/12345",
        "~/a.md",
        "C:\\notes\\a.md",
    ],
)
def test_a_shared_value_of_any_kind_is_never_called_unlinked(value: object) -> None:
    for key in ("order_id", "ticketId", "item_ids", "uuid", "page_number", "lang_code", "path"):
        read = {key: value, "user_id": "u_1234"}
        write = {key: value, "user_id": "u_5678"}
        assert after_failure.link_of(ids_of(read), ids_of(write)).rule != "unlinked", key
        # The same value deep inside other arguments
        nested = {"orders": [{"items": [read]}]}
        assert after_failure.link_of(ids_of(nested), ids_of(write)).rule != "unlinked", key


def test_web_requests_are_linked_by_the_id_in_their_path() -> None:
    read = web_ids_of("/orders/12345")
    assert after_failure.link_of(read, web_ids_of("/orders/12345/cancel")).rule == "data"
    assert after_failure.link_of(read, ids_of({"order_id": 12345})).rule == "data"
    assert after_failure.link_of(read, web_ids_of("/orders/54321")).rule == "unlinked"

    encoded = web_ids_of("/files/report%2D1")
    assert after_failure.link_of(encoded, web_ids_of("/files/report-1")).rule == "data"


def test_the_same_value_has_another_hash_in_another_run() -> None:
    arguments = {"order_id": "a1234"}
    first_run, second_run = ids_of(arguments, "key-a"), ids_of(arguments, "key-b")
    assert after_failure.link_of(first_run, first_run).rule == "data"
    assert after_failure.link_of(first_run, second_run).rule == "unlinked"


@pytest.mark.parametrize(
    "damaged", ["x", {"a": 1}, [None, "x", {"key": 5, "h": "a"}, {"key": "k"}, {"h": "a"}]]
)
def test_damaged_ids_in_a_record_are_skipped(damaged: object) -> None:
    write = ids_of({"order_id": "a1234"})
    assert after_failure.link_of({"ids": damaged}, write).rule == "time"


def test_a_read_whose_result_was_replaced_by_an_error_is_linked_like_a_failed_one() -> None:
    """The arguments are those of the Deep Agents add-note run."""
    read = record_line("tool:read_file", 0, {"file_path": "/notes/todo.md", "limit": 100})
    read["fault"] = {"do": "replace", "when": "first 1", "n": 1, "as_error": True}
    read["changed"] = {"count": 1, "parts": ["result"], "as_error": True}
    note = "- book the audit meeting\n"
    same_file = record_line("tool:edit_file", 50, {"file_path": "/notes/todo.md", "content": note})
    other_file = record_line("tool:edit_file", 70, {"file_path": "/other/todo.md", "content": note})

    found = after_failure.find(
        [read, same_file, other_file], run_findings.matcher(("tool:edit_file",))
    )
    assert found is not None
    assert found.writes == [same_file]
    assert found.links == [after_failure.Link("data", ("file_path",))]
    assert found.unlinked == [other_file]


# For each run, the rule, the matched keys, the flagged writes and the writes not flagged.
EXPECTED = {
    "run-8d636793269b": ("data", ("reservation_id",), ["tool:update_reservation_passengers"], []),
    "run-519f03f99ad7": ("data", ("reservation_id",), ["tool:update_reservation_passengers"], []),
    "run-82edc4c35b11": (None, (), [], ["tool:book_reservation"]),
    "run-f98fba9bb94e": (None, (), [], ["tool:book_reservation"]),
    "run-123530cf3b09": ("time", (), ["tool:update_seat"], []),
    "run-a302f4eaffd5": ("time", (), ["tool:cancel_flight"], []),
}


@pytest.mark.parametrize("run", REAL_RUNS, ids=lambda run: run["run"])
def test_each_recorded_run_gets_the_expected_result(run: Mapping[str, Any]) -> None:
    rule, keys, flagged, unlinked = EXPECTED[run["run"]]
    is_listed_write = run_findings.matcher(tuple(run["writes"]))
    found = after_failure.find(run["lines"], is_listed_write)
    assert found is not None
    assert found.rule == rule
    assert findings.matched_keys(found) == keys
    assert [write["call"] for write in found.writes] == flagged
    assert [write["call"] for write in found.unlinked] == unlinked
    assert (findings.write_after_failed_read(found) is not None) == bool(flagged)

    # Without the ids there is only time to go by, so every write is flagged.
    lines = [{k: v for k, v in line.items() if k != "ids"} for line in run["lines"]]
    found = after_failure.find(lines, is_listed_write)
    assert found is not None
    assert {link.rule for link in found.links} == {"time"}
    assert found.unlinked == []


def test_the_recorded_runs_hold_the_ids_that_scrimmage_reads_today() -> None:
    lines = [
        line
        for run in REAL_RUNS
        for line in run["lines"]
        if line.get("ids") and len(line["args"]["preview"]) < 200  # longer previews are cut
    ]
    assert len(lines) >= 10
    for line in lines:
        assert line["ids"] == linked_values.of_document(json.loads(line["args"]["preview"]))
