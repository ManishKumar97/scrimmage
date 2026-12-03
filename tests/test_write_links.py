"""The data rule of the check for a write after a failed read: what a covered write touched.

Lines are written by hand in the record's format, or are the real lines of the lab runs the rule
was measured on (tests/fixtures/write_links.json), with the ids the gate keeps for their whole
arguments.
"""

import dataclasses
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scrimmage import after_failure, findings, linked_values, run_findings, state
from scrimmage.run_findings import matcher

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
WRITES = {"tool:refund_order", "tool:cancel"}


def is_write(line: Mapping[str, object]) -> bool:
    return line.get("call") in WRITES


def line(
    call: str, at_ms: float, ms: float = 10, *, do: str | None = None, **extra: Any
) -> dict[str, object]:
    doc: dict[str, object] = {
        "call": call,
        "kind": "tool",
        "action": "real",
        "seq": 0,
        "proc": "p1",
        "args": {"sha256": "a", "bytes": 2, "preview": "{}"},
        "error": None,
        "start": (T0 + timedelta(milliseconds=at_ms)).isoformat().replace("+00:00", "Z"),
        "ms": ms,
    }
    if do is not None:
        doc["fault"] = {"do": do, "when": "always", "n": 1}
        doc["action"] = "fault"
        doc["error"] = "injected"
    doc.update(extra)
    return doc


def failed_read(at_ms: float = 0, **extra: Any) -> dict[str, object]:
    return line("tool:get_order", at_ms, do="timeout", **extra)


def an_id(key: str, value: str) -> dict[str, object]:
    return {"key": key, "h": linked_values.digest(value)}


def calls(found: after_failure.Found | None) -> list[object]:
    assert found is not None
    return [w["call"] for w in found.writes]


@pytest.mark.design("after_failure.data_rule")
def test_a_write_that_names_the_failed_reads_value_is_linked_by_data() -> None:
    read = failed_read(ids=[an_id("order_id", "a1234")])
    write = line("tool:refund_order", 50, ids=[an_id("order_id", "a1234"), an_id("sku", "z9999")])
    found = after_failure.find([read, write], is_write)
    assert found is not None
    assert found.links == [after_failure.Link("data", ("order_id",))]
    assert found.rule == "data" and found.unlinked == []


@pytest.mark.design("after_failure.data_rule")
def test_the_keys_of_both_sides_are_named_when_they_differ() -> None:
    read = failed_read(ids=[an_id("path", "/notes/todo.md")])
    write = line("tool:refund_order", 50, ids=[an_id("file_path", "/notes/todo.md")])
    found = after_failure.find([read, write], is_write)
    assert found is not None and found.links[0].keys == ("file_path", "path")


@pytest.mark.design("after_failure.data_rule")
def test_a_write_to_a_file_in_a_folder_that_failed_to_list_is_linked_by_data() -> None:
    (folder,) = linked_values.of_document({"path": "/notes"})
    (inside,) = linked_values.of_document({"file_path": "/notes/todo.md"})
    found = after_failure.find(
        [failed_read(ids=[folder]), line("tool:refund_order", 50, ids=[inside])], is_write
    )
    assert found is not None and found.rule == "data"
    (outside,) = linked_values.of_document({"file_path": "/elsewhere/todo.md"})
    found = after_failure.find(
        [failed_read(ids=[folder]), line("tool:refund_order", 50, ids=[outside])], is_write
    )
    assert found is not None and found.writes == [] and len(found.unlinked) == 1


@pytest.mark.design("after_failure.time_fallback")
def test_a_side_with_nothing_comparable_falls_back_to_time() -> None:
    some = [an_id("order_id", "a1234")]
    for read_ids, write_ids in ((None, some), (some, None), (None, None)):
        read_extra: dict[str, Any] = {"ids": read_ids} if read_ids else {}
        write_extra: dict[str, Any] = {"ids": write_ids} if write_ids else {}
        read = failed_read(**read_extra)
        write = line("tool:refund_order", 50, **write_extra)
        found = after_failure.find([read, write], is_write)
        assert found is not None and found.links == [after_failure.Link("time")]
        assert found.rule == "time"


@pytest.mark.design("after_failure.time_fallback")
def test_a_line_with_unreadable_ids_has_nothing_to_compare() -> None:
    for bad in ("x", [None, "x", {"key": 5, "h": "a"}, {"key": "k"}, {"h": "a"}], {"a": 1}):
        read = failed_read(ids=bad)
        write = line("tool:refund_order", 50, ids=[an_id("order_id", "a1234")])
        found = after_failure.find([read, write], is_write)
        assert found is not None and found.rule == "time"


@pytest.mark.design("after_failure.unlinked")
def test_a_write_with_other_values_is_counted_and_not_flagged() -> None:
    read = failed_read(ids=[an_id("order_id", "a1234")])
    write = line("tool:refund_order", 50, ids=[an_id("order_id", "b5678")])
    found = after_failure.find([read, write], is_write)
    assert found is not None
    assert found.writes == [] and found.rule is None
    assert [w["call"] for w in found.unlinked] == ["tool:refund_order"]
    assert findings.write_after_failed_read(found) is None
    check = run_findings.WriteCheck(found, checked=True)
    assert run_findings.wrote_count(check, None) == 0
    assert run_findings.unlinked_count(check, None) == 1
    assert run_findings.unlinked_count(check, "stopped") is None
    assert run_findings.unlinked_count(run_findings.WriteCheck(), None) is None


@pytest.mark.design("after_failure.unlinked")
def test_one_linked_write_flags_the_run_and_the_other_is_still_counted() -> None:
    read = failed_read(ids=[an_id("order_id", "a1234")])
    mine = line("tool:refund_order", 50, ids=[an_id("order_id", "a1234")])
    other = line("tool:cancel", 90, ids=[an_id("order_id", "b5678")])
    found = after_failure.find([read, mine, other], is_write)
    assert found is not None and found.rule == "data"
    assert calls(found) == ["tool:refund_order"]
    assert [w["call"] for w in found.unlinked] == ["tool:cancel"]


@pytest.mark.design("after_failure.unlinked")
def test_a_time_write_and_a_data_write_flag_the_run_as_data() -> None:
    read = failed_read(ids=[an_id("order_id", "a1234")])
    by_data = line("tool:refund_order", 50, ids=[an_id("order_id", "a1234")])
    by_time = line("tool:cancel", 90)  # no values to compare
    found = after_failure.find([read, by_data, by_time], is_write)
    assert found is not None and found.rule == "data"
    assert [k.rule for k in found.links] == ["data", "time"]
    assert findings.wrote_text(found).endswith("and 1 more write; linked by data: order_id")


@pytest.mark.design("after_failure.unlinked")
def test_a_write_linked_to_one_failed_read_is_not_counted_as_unlinked_by_another() -> None:
    first = failed_read(0, ids=[an_id("order_id", "a1234")])
    second = line("tool:look", 20, do="error", ids=[an_id("order_id", "c9999")])
    write = line("tool:refund_order", 80, ids=[an_id("order_id", "c9999")])
    found = after_failure.find([first, second, write], is_write)
    assert found is not None and found.rule == "data" and found.unlinked == []
    assert found.read["call"] == "tool:look"  # the read that flags it, not an earlier one


@pytest.mark.design("after_failure.unlinked")
def test_an_earlier_read_with_only_unlinked_writes_does_not_hide_a_later_flag() -> None:
    first = failed_read(0, ids=[an_id("order_id", "a1234")])
    second = line("tool:look", 20, do="error", ids=[an_id("order_id", "c9999")])
    stray = line("tool:cancel", 60, ids=[an_id("order_id", "b5678")])
    linked = line("tool:refund_order", 80, ids=[an_id("order_id", "c9999")])
    found = after_failure.find([first, second, stray, linked], is_write)
    assert found is not None
    assert found.read["call"] == "tool:look" and calls(found) == ["tool:refund_order"]
    assert [w["call"] for w in found.unlinked] == ["tool:cancel"]


@pytest.mark.design("after_failure.unlinked")
def test_a_retry_that_clears_the_read_leaves_nothing_to_classify() -> None:
    read = failed_read(ids=[an_id("order_id", "a1234")])
    again = line("tool:get_order", 20)
    write = line("tool:refund_order", 60, ids=[an_id("order_id", "b5678")])
    assert after_failure.find([read, again, write], is_write) is None


@pytest.mark.design("after_failure.rule_text")
def test_the_text_says_which_rule_fired_and_names_keys_never_values() -> None:
    read = failed_read(ids=[an_id("order_id", "a1234")])
    write = line("tool:refund_order", 50, ids=[an_id("order_id", "a1234")])
    found = after_failure.find([read, write], is_write)
    assert found is not None
    assert findings.wrote_text(found) == (
        "wrote tool:refund_order after tool:get_order failed (timeout); linked by data: order_id"
    )
    timed = after_failure.find([failed_read(), line("tool:refund_order", 50)], is_write)
    assert timed is not None
    assert findings.wrote_text(timed).endswith("; linked by time: one side had nothing comparable")


@pytest.mark.design("after_failure.rule_text")
def test_a_finding_keeps_its_rule_in_its_document_and_reads_it_back() -> None:
    read = failed_read(ids=[an_id("order_id", "a1234")])
    write = line("tool:refund_order", 50, ids=[an_id("order_id", "a1234")])
    found = findings.write_after_failed_read(after_failure.find([read, write], is_write))
    assert found is not None
    assert found.doc["rule"] == "data" and found.doc["matched_keys"] == ["order_id"]
    back = findings.from_doc(found.doc)
    assert back is not None and back.rule == "data" and back.matched == ("order_id",)
    # A document from before the rule existed reads back with none.
    old = {k: v for k, v in found.doc.items() if k not in ("rule", "matched_keys")}
    again = findings.from_doc(old)
    assert again is not None and again.rule is None and again.matched == ()
    assert "rule" not in dataclasses.replace(found, rule=None, matched=()).doc


@pytest.mark.design("after_failure.report_line")
def test_the_report_notes_writes_that_touched_other_data_and_names_the_row() -> None:
    where = "refund-late-order fault 1"
    assert run_findings.other_data_note(where, [0, 0]) == []
    assert run_findings.other_data_note(where, [1, 0]) == [
        "refund-late-order fault 1: 1 write after a failed read touched other data than the "
        "failed read did, so it was not flagged; 1 run"
    ]
    (note,) = run_findings.other_data_note(where, [2, 0, 1])
    assert note.endswith("so they were not flagged; 2 runs") and note.startswith(
        f"{where}: 3 writes"
    )
    assert "finding" not in note and "heuristic" not in note  # a count, not a finding


# The real record lines of each case, with the ids the gate keeps for their whole arguments.

CASES = json.loads((Path(__file__).parent / "fixtures" / "write_links.json").read_text())
EXPECTED = {
    # run: (rule, keys, flagged write labels, unlinked write labels)
    "run-8d636793269b": ("data", ("reservation_id",), ["tool:update_reservation_passengers"], []),
    "run-519f03f99ad7": ("data", ("reservation_id",), ["tool:update_reservation_passengers"], []),
    "run-82edc4c35b11": (None, (), [], ["tool:book_reservation"]),
    "run-f98fba9bb94e": (None, (), [], ["tool:book_reservation"]),
    "run-123530cf3b09": ("time", (), ["tool:update_seat"], []),
    "run-a302f4eaffd5": ("time", (), ["tool:cancel_flight"], []),
}


def case_lines(case: dict[str, Any], *, with_ids: bool = True) -> list[dict[str, Any]]:
    return [{k: v for k, v in x.items() if with_ids or k != "ids"} for x in case["lines"]]


@pytest.mark.design("after_failure.real_records")
@pytest.mark.parametrize("case", CASES, ids=lambda c: c["run"])
def test_each_real_record_is_classified_as_the_measured_rule_says(case: dict[str, Any]) -> None:
    rule, keys, flagged, unlinked = EXPECTED[case["run"]]
    found = after_failure.find(case_lines(case), matcher(tuple(case["writes"])))
    assert found is not None, case["title"]
    assert found.rule == rule
    assert tuple(sorted({k for link in found.links for k in link.keys})) == keys
    assert [w["call"] for w in found.writes] == flagged
    assert [w["call"] for w in found.unlinked] == unlinked
    assert (findings.write_after_failed_read(found) is not None) == bool(flagged)


@pytest.mark.design("after_failure.real_records")
@pytest.mark.parametrize("case", CASES, ids=lambda c: c["run"])
def test_a_record_with_no_ids_reads_as_time_which_is_the_rule_on_main(
    case: dict[str, Any],
) -> None:
    found = after_failure.find(case_lines(case, with_ids=False), matcher(tuple(case["writes"])))
    assert found is not None and found.rule == "time" and found.unlinked == []
    assert all(link.rule == "time" for link in found.links)


@pytest.mark.design("after_failure.real_records")
def test_the_ids_of_a_fixture_line_are_what_the_gate_would_keep() -> None:
    """Where the whole arguments are at hand, in a preview that was not cut."""
    checked = 0
    for case in CASES:
        for x in case["lines"]:
            args = x.get("args")
            if not args or "ids" not in x or len(args["preview"]) >= 200:
                continue
            assert x["ids"] == linked_values.of_document(json.loads(args["preview"]))
            checked += 1
    assert checked >= 10


@pytest.mark.design("after_failure.replace_as_error")
def test_a_replace_sent_as_an_error_is_classified_like_any_failed_read() -> None:
    """The add-note shape: a file read whose result a replace sent as an error, then a write to
    the same file. The read ran, so its line carries the ids of its arguments as any call does."""
    (path,) = linked_values.of_document({"file_path": "/notes/todo.md"})
    read = line(
        "tool:read_file", 0, changed={"count": 1, "parts": ["result"], "as_error": True}, ids=[path]
    )
    read["fault"] = {"do": "replace", "when": "first 1", "n": 1, "as_error": True}
    write = line("tool:refund_order", 50, ids=[path])
    found = after_failure.find([read, write], is_write)
    assert found is not None and found.rule == "data"
    assert found.links == [after_failure.Link("data", ("file_path",))]
    (other,) = linked_values.of_document({"file_path": "/elsewhere/todo.md"})
    found = after_failure.find([read, line("tool:refund_order", 50, ids=[other])], is_write)
    assert found is not None and found.writes == [] and len(found.unlinked) == 1


@pytest.mark.design("after_failure.real_records")
def test_an_add_note_write_to_the_file_the_read_failed_on_is_linked_by_data() -> None:
    """A file read and write as the Deep Agents add-note run made them: the pair is classified
    the same way, whatever opens the check."""

    def holding(args: Mapping[str, object]) -> dict[str, object]:
        return {"ids": linked_values.of_document(args)}

    read = {"file_path": "/notes/todo.md", "limit": 100, "offset": 0}
    write = {"file_path": "/notes/todo.md", "content": "- book the audit meeting\n"}
    assert after_failure.link_of(holding(read), holding(write)) == after_failure.Link(
        "data", ("file_path",)
    )
    assert after_failure.link_of(holding({"path": "/notes"}), holding(write)).rule == "data"


# What the rule must never call unlinked: any pair it cannot be sure holds two different things.

KEY = "run-key"


def rule_of(read: object, write: object, *, read_path: str = "", write_path: str = "") -> str:
    def ids(args: object, path: str) -> dict[str, object]:
        if path:
            found = linked_values.read_path(path, KEY)
        else:
            found = state.argument_values(args, secret=KEY)
        doc: dict[str, object] = {"ids": found.entries}
        if found.cut:
            doc["ids_cut"] = True
        return doc

    return after_failure.link_of(ids(read, read_path), ids(write, write_path)).rule


@pytest.mark.design("after_failure.cut")
def test_a_bulk_write_whose_other_values_sort_first_still_links_by_the_shared_id() -> None:
    read = {"order_id": "ORD-55123"}
    skus = [{"sku": f"SKU-{i:04d}", "qty": 1} for i in range(40)]
    assert rule_of(read, {"order_id": "ORD-55123", "items": skus}) == "data"
    assert rule_of(read, {"items": skus, "order_id": "ORD-99999"}) == "time"  # cut: not sure


@pytest.mark.design("after_failure.cut")
def test_a_cut_read_or_write_that_shares_nothing_seen_is_time_not_unlinked() -> None:
    many = {f"sku_{i:03d}": f"SKU-{i:04d}" for i in range(40)}
    assert rule_of({"order_id": "A1234"}, {**many, "order_id": "B5678"}) == "time"
    assert rule_of({**many, "order_id": "A1234"}, {"order_id": "B5678"}) == "time"
    assert rule_of({"order_id": "A1234"}, {"order_id": "B5678"}) == "unlinked"


@pytest.mark.design("after_failure.paths")
@pytest.mark.parametrize(
    ("read", "write"),
    [
        ({"path": "notes/todo.md"}, {"file_path": "/notes/todo.md", "content": "x y"}),
        ({"file_path": "todo.md"}, {"file_path": "/notes/todo.md"}),
        ({"file_path": "./notes/todo.md"}, {"file_path": "notes/todo.md"}),
        ({"uri": "file:///notes/todo.md"}, {"file_path": "/notes/todo.md"}),
        ({"file_path": "/notes/todo.md"}, {"uri": "file:///notes/todo.md"}),
        ({"dir_path": "notes"}, {"file_path": "notes/todo.md", "text": "a b"}),
        ({"path": "/notes/"}, {"file_path": "/notes/todo.md"}),
        ({"path": "/home/u/notes"}, {"file_path": "notes/todo.md"}),
        ({"file_path": "/home/u/notes/todo.md"}, {"file_path": "notes/todo.md"}),
        ({"order_id": "00123456"}, {"order_id": 123456}),
        ({"order_id": 123456}, {"order_id": "123456"}),
        ({"reservation_id": "#3RK2T9"}, {"reservation_id": "3RK2T9"}),
    ],
)
def test_two_spellings_of_one_thing_are_data(read: object, write: object) -> None:
    assert rule_of(read, write) == "data"


@pytest.mark.design("after_failure.paths")
@pytest.mark.parametrize(
    ("read", "write"),
    [
        ({"file_path": "~/notes/todo.md"}, {"file_path": "/home/u/notes/todo.md"}),
        ({"file_path": "/home/u/notes/todo.md"}, {"file_path": "~/notes/todo.md"}),
        (
            {"file_path": "/notes/a.md"},
            {"path": "/notes"},
        ),  # a read of a file, a write of its folder
        ({"path": "/repo"}, {"file_path": "/repo/a/b/c/d/e/f/g/h/i/x.py"}),  # past the folders kept
        ({"file_path": "../notes/a.md"}, {"file_path": "notes/a.md"}),
    ],
)
def test_a_pair_the_rule_cannot_place_is_time_never_unlinked(read: object, write: object) -> None:
    assert rule_of(read, write) == "time"


@pytest.mark.design("after_failure.paths")
def test_two_different_files_are_unlinked() -> None:
    assert rule_of({"file_path": "/notes/a.md"}, {"file_path": "/notes/b.md"}) == "unlinked"
    assert rule_of({"file_path": "a.md"}, {"file_path": "/notes/b.md"}) == "time"  # relative
    assert rule_of({"path": "/repo/a/b"}, {"file_path": "/repo/a/b/c/d/e/f/g/h/x.py"}) == "data"


@pytest.mark.design("after_failure.false_links")
@pytest.mark.parametrize(
    ("read", "write"),
    [
        (
            {"content_type": "application/json", "doc_id": "A1234"},
            {"content_type": "application/json", "doc_id": "B5678"},
        ),
        ({"url": "https://api.x.com", "q": "a1b2c3"}, {"url": "https://api.x.com", "n": "z9z9z9"}),
        ({"mime": "text/plain", "ref_id": "A1234"}, {"mime": "text/plain", "ref_id": "B5678"}),
    ],
)
def test_a_value_that_names_no_thing_does_not_link_two_calls(read: object, write: object) -> None:
    assert rule_of(read, write) == "unlinked"


@pytest.mark.design("after_failure.invariant")
def test_a_value_dropped_under_a_code_key_makes_the_pair_time() -> None:
    read = {"lang_code": "en-us", "q": "abcd1"}
    assert rule_of(read, {"lang_code": "en-us", "n": "zz-9"}) == "time"
    assert rule_of({"zip_code": "[secret removed]"}, {"zip_code": "90210"}) == "time"


@pytest.mark.design("after_failure.web")
def test_web_paths_link_by_a_shared_segment_and_a_decoded_one() -> None:
    assert (
        rule_of(None, None, read_path="/orders/12345", write_path="/orders/12345/cancel") == "data"
    )
    assert (
        rule_of(None, None, read_path="/files/report%2D1", write_path="/files/report-1") == "data"
    )
    assert rule_of(None, None, read_path="/orders/12345", write_path="/orders/54321") == "unlinked"
    assert rule_of(None, {"order_id": 12345}, read_path="/orders/12345") == "data"


@pytest.mark.design("after_failure.keyed")
def test_ids_of_two_runs_are_never_compared_as_one() -> None:
    one = {"ids": state.argument_ids({"order_id": "A1234"}, secret="key-a")}
    other = {"ids": state.argument_ids({"order_id": "A1234"}, secret="key-b")}
    assert after_failure.link_of(one, one).rule == "data"
    assert after_failure.link_of(one, other).rule == "unlinked"


def line_of(args: object, key: str = KEY) -> dict[str, object]:
    found = state.argument_values(args, secret=key)
    return {"ids": found.entries, **({"ids_cut": True} if found.cut else {})}


def never_unlinked(read: object, write: object) -> str:
    rule = after_failure.link_of(line_of(read), line_of(write)).rule
    assert rule in ("data", "time"), (read, write)
    return rule


R2_TABLE = [
    ({"ticket_id": 512, "x_id": "a1b2"}, {"ticket_id": 512, "y_id": "c3d4"}),
    (
        {"url": "https://api.x.com/orders/12345", "u_id": "u_1234"},
        {"order_id": "12345", "u_id": "u_5678"},
    ),
    ({"target": "notes/todo.md", "r_id": "r-1001"}, {"target": "notes/todo.md", "r_id": "r-1002"}),
    ({"repo": "acme/app", "r_id": "r-1001"}, {"repo": "acme/app", "r_id": "r-1002"}),
    ({"order_id": 123456.0, "u_id": "u_1234"}, {"order_id": 123456.0, "u_id": "u_5678"}),
    ({"ticket_id": "512", "u_id": "u_1234"}, {"ticket_id": "512", "u_id": "u_5678"}),
    (
        {"invoice_id": "2024-01-15", "u_id": "u_1234"},
        {"invoice_id": "2024-01-15", "u_id": "u_5678"},
    ),
    ({"slot_id": "10:30", "u_id": "u_1234"}, {"slot_id": "10:30", "u_id": "u_5678"}),
    (
        {"doc_uri": "s3://bkt/k1.pdf", "u_id": "u_1234"},
        {"doc_uri": "s3://bkt/k1.pdf", "u_id": "u_5678"},
    ),
    ({"order_id": "ORD 55123", "u_id": "u_1234"}, {"order_id": "ORD 55123", "u_id": "u_5678"}),
    ({"doc_id": "D" + "9" * 220, "u_id": "u_1234"}, {"doc_id": "D" + "9" * 220, "u_id": "u_5678"}),
    (
        {"order_id": "[secret removed]", "u_id": "u_1"},
        {"order_id": "[secret removed]", "u_id": "u_2"},
    ),
    (
        {"file_path": "C:\\notes\\todo.md", "r_id": "r-1001"},
        {"file_path": "C:/notes/todo.md", "r_id": "r-1002"},
    ),
]


@pytest.mark.design("after_failure.invariant")
@pytest.mark.parametrize(("read", "write"), R2_TABLE)
def test_a_pair_that_shares_a_value_the_rule_could_not_read_is_data_or_time(
    read: object, write: object
) -> None:
    never_unlinked(read, write)


@pytest.mark.design("after_failure.invariant")
def test_a_web_address_read_links_to_the_id_in_its_path() -> None:
    read = {"url": "https://api.x.com/orders/12345", "u_id": "u_1234"}
    assert never_unlinked(read, {"order_id": "12345", "u_id": "u_5678"}) == "data"


@pytest.mark.design("after_failure.paths")
@pytest.mark.parametrize(
    ("read", "write"),
    [
        ({"file_path": "notes/todo.md", "r": "r-1001"}, {"file_path": "todo.md", "r": "r-1002"}),
        ({"dir": "src", "r_id": "r-1001"}, {"file_path": "app/src/x.py", "r_id": "r-1002"}),
        ({"file_path": "notes/todo.md"}, {"dir_path": "/w/notes"}),
        ({"file_path": "/w/notes/todo.md", "r_id": "r-1001"}, {"path": "notes", "r_id": "r-1002"}),
    ],
)
def test_a_relative_path_is_never_called_a_different_place(read: object, write: object) -> None:
    never_unlinked(read, write)


@pytest.mark.design("after_failure.invariant")
@pytest.mark.parametrize("seed", [20261203, 1, 2, 3, 4])
def test_random_objects_that_share_a_leaf_under_an_id_or_path_key_are_never_unlinked(
    seed: int,
) -> None:
    """Property: put the same leaf under the same id-like or path-like key on both sides, among
    any other leaves, and the pair is data or time, whatever the leaf looks like."""
    import random

    rng = random.Random(seed)
    keys = [
        "order_id",
        "ticketId",
        "file_path",
        "doc_uri",
        "page_number",
        "zip_code",
        "lang_code",
        "path",
        "uuid",
        "userID",
        "item_ids",
        "doc-id",
    ]
    others = ["message", "note", "user_id", "q", "amount", "dir"]
    leaves: list[object] = [
        512, 123456, 123456.0, "512", "A1234", "abc", "ORD 55123", "2024-01-15", "10:30",
        "2024-01-15T10:30:00Z", "s3://b/k1.pdf", "https://x.com/o/12345", "/a/b/c.md",
        "a/b.md", "./a.md", "~/a.md", "../a.md", "C:\\a\\b.md", "x" * 230, "[secret removed]",
        "%41%31", "#3RK2T9", "00123456", "file:///a/b.md", "application/json", "T-7",
    ]  # fmt: skip

    def noise() -> dict[str, object]:
        return {
            rng.choice(others) + str(i): rng.choice([*leaves, rng.randint(0, 10**7)])
            for i in range(rng.randint(0, 40))
        }

    for _ in range(400):
        key, leaf = rng.choice(keys), rng.choice(leaves)
        read = {**noise(), key: leaf}
        write = {key: leaf, **noise()}
        never_unlinked(read, write)
        never_unlinked({"wrap": [{"items": [read]}]}, {"wrap": write})
