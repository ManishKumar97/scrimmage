"""Which values of a call's arguments can tie it to another call, such as an id or a path."""

import json
from typing import cast

import pytest

from scrimmage import state
from scrimmage.linked_values import (
    HASH_CHARS,
    MAX_DEPTH,
    MAX_IDS,
    MAX_LEAVES,
    Values,
    digest,
    of_document,
    read,
    read_path,
    read_text,
)


def only_entry(arguments: object) -> dict[str, object]:
    (entry,) = of_document(arguments)
    return entry


@pytest.mark.parametrize(
    "key",
    [
        "id",
        "ids",
        "order_id",
        "item_ids",
        "orderId",
        "orderID",
        "userIds",
        "doc-id",
        "doc-ids",
        "uuid",
        "order_number",
        "api_key",
        "booking_ref",
        "locator",
        "confirmationCode",
        "file_path",
    ],
)
def test_a_value_without_a_digit_counts_under_a_key_that_names_one_thing(key: str) -> None:
    assert only_entry({key: "ABCDEF"})["key"] == key


@pytest.mark.parametrize(
    ("arguments", "key", "value"),
    [
        ({"anything": "NM1VX1"}, "anything", "nm1vx1"),
        ({"order_id": 1234}, "order_id", "1234"),
        ({"zip_code": "90210"}, "zip_code", "90210"),
        ({"url": "https://api.x.com/v2/orders/12345?page=2"}, "path", "12345"),
        # A method's own object is not an argument
        ({"self": "<Bound-object-12345678>", "order_id": "A1234"}, "order_id", "a1234"),
    ],
)
def test_an_id_or_a_number_is_kept_as_a_hash(
    arguments: dict[str, object], key: str, value: str
) -> None:
    assert read(arguments) == Values([{"key": key, "h": digest(value)}], cut=False)


@pytest.mark.parametrize(
    "arguments",
    [
        {"order_id": 1},
        {"order_id": 123},
        {"order_id": "123"},
        {"answer_id": "yes"},
        {"order_id": 123456.0},
        {"order_id": "ORD 55123"},
        {"order_id": "D" * 201},
        {"invoice_id": "2024-05-26"},
        {"invoice_id": "2024-05-26T10:30:00Z"},
        {"slot_id": "10:30"},
        {"slot_id": "10:30:15+02:00"},
        {"lang_code": "en-us"},
        {"doc_uri": "s3://bucket/report.pdf"},
    ],
)
def test_an_id_that_cannot_be_compared_is_left_out_and_the_list_says_so(arguments: object) -> None:
    assert read(arguments) == Values([], cut=True)


@pytest.mark.parametrize(
    "arguments",
    [
        {"city": "Austin"},
        {"paid": "monthly"},  # ends in id but is not one
        {"amount": 34800},
        {"message": "Please move me to seat 18A on flight HAT271."},
        {"content_type": "application/json"},
        {"url": "https://api.x.com/v1"},
        {"order_id": None, "flag_id": True, "note_id": ""},
    ],
)
def test_ordinary_arguments_tie_nothing_together(arguments: object) -> None:
    assert read(arguments) == Values([], cut=False)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"id": " nm1vx1 "}, {"id": "NM1VX1"}),
        ({"id": "\uff2e\uff2d\uff11\uff36\uff38\uff11"}, {"id": "NM1VX1"}),  # full-width letters
        ({"id": "#NM1VX1"}, {"id": "NM1VX1"}),
        ({"id": "00123456"}, {"id": 123456}),
        ({"path": "./notes/todo.md"}, {"path": "notes/todo.md"}),
        ({"path": "notes/./todo.md"}, {"path": "notes/todo.md"}),
        ({"path": "notes//todo.md"}, {"path": "notes/todo.md"}),
        ({"path": "notes/todo.md/"}, {"path": "notes/todo.md"}),
        ({"path": "C:\\notes\\todo.md"}, {"path": "c:/notes/todo.md"}),
        ({"uri": "file:///notes/todo.md"}, {"path": "/notes/todo.md"}),
        ({"uri": "file://localhost/notes/todo.md"}, {"path": "/notes/todo.md"}),
    ],
)
def test_two_spellings_of_one_value_have_the_same_hash(first: object, second: object) -> None:
    assert only_entry(first)["h"] == only_entry(second)["h"]


def test_values_are_found_in_nested_objects_and_lists() -> None:
    flights = [{"flight_number": "HAT271"}, {"flight_number": "HAT033"}]
    assert of_document({"flights": flights, "ids": ["A1B2C3"]}) == [
        {"key": "flight_number", "h": digest("hat271")},
        {"key": "flight_number", "h": digest("hat033")},
        {"key": "ids", "h": digest("a1b2c3")},
    ]


def test_a_repeated_value_is_kept_once_for_each_key() -> None:
    entries = of_document({"from_id": "X1234", "to_ids": ["X1234", "X1234"]})
    assert [entry["key"] for entry in entries] == ["from_id", "to_ids"]


def test_a_long_list_is_cut_and_keeps_the_ids_first() -> None:
    products = {f"sku_{number}": f"SKU-{number:04d}" for number in range(MAX_IDS)}
    assert not read(products).cut
    values = read({**products, "order_id": "ORD-55123"})
    assert values.cut
    assert len(values.entries) == MAX_IDS
    assert "order_id" in [entry["key"] for entry in values.entries]


def test_arguments_too_deep_or_too_many_to_read_are_cut_and_never_raise() -> None:
    nested: object = {"order_id": "A1234"}
    for _ in range(MAX_DEPTH):
        nested = {"x": nested}
    assert read(nested) == Values([], cut=True)
    assert read_text("[" * 100_000 + "]" * 100_000) == Values([], cut=True)
    assert read(["word"] * (MAX_LEAVES + 5)) == Values([], cut=True)
    assert read_text("not JSON") == Values([], cut=False)


def test_an_absolute_path_lists_its_folders_and_its_shorter_forms() -> None:
    assert only_entry({"file_path": "/Notes//a/../todo.md"}) == {
        "key": "file_path",
        "h": digest("/notes/todo.md"),
        "up": [digest("/notes")],
        "tails": [digest("notes/todo.md"), digest("todo.md"), digest("notes")],
    }
    assert "up" not in only_entry({"file_path": "/todo.md"})  # the root would match every file


def test_a_relative_path_lists_its_folders_and_may_be_in_any_place() -> None:
    # A slash makes a value a path under any key.
    assert only_entry({"repo": "acme/app"}) == {
        "key": "repo",
        "h": digest("acme/app"),
        "up": [digest("acme")],
        "rel": True,
        "open": True,
    }


def test_a_file_lists_the_hash_of_the_folder_it_is_in() -> None:
    folder = only_entry({"path": "/notes"})
    file = only_entry({"file_path": "/notes/todo.md"})
    other_file = only_entry({"file_path": "/other/todo.md"})
    assert folder["h"] in cast("list[object]", file["up"])
    assert folder["h"] not in cast("list[object]", other_file["up"])


def test_a_path_in_a_home_folder_or_too_deep_to_list_is_marked_open() -> None:
    assert only_entry({"file_path": "~/notes/todo.md"})["open"] is True
    assert only_entry({"file_path": "/a/b/c/d/e/f/g/h/i/j/x.py"})["open"] is True
    assert "open" not in only_entry({"file_path": "/a/b/c/d/e/f/g/x.py"})


def test_a_web_path_gives_only_its_parts_that_look_like_an_id() -> None:
    order: dict[str, object] = {"key": "path", "h": digest("a1234")}
    assert read_path("/api/v2/orders/A1234/cancel?page=20245") == Values([order], cut=False)
    assert read_path("/api/v2024/orders/12") == Values([], cut=False)  # a version, a short number
    report: dict[str, object] = {"key": "path", "h": digest("report-1")}
    assert read_path("/files/report%2D1") == Values([report], cut=False)


@pytest.mark.parametrize("marker", ["[secret removed]", "[removed]"])
def test_a_removed_secret_never_ties_two_calls_together(marker: str) -> None:
    known = digest("a1234")
    for secret in (marker, f"key-1234-{marker}", f"https://api.x.com/orders/{marker}"):
        values = read({"order_id": secret, "ref_id": "A1234"})
        assert values == Values([{"key": "ref_id", "h": known}], cut=True)
    assert read({"zip_code": marker}) == Values([], cut=True)
    # The rest of a web path still counts.
    values = read_path(f"/orders/A1234/{marker}")
    assert values == Values([{"key": "path", "h": known}], cut=True)


def test_secrets_are_removed_before_the_values_are_read() -> None:
    arguments = {"order_id": "A1B2C3D4E5F6", "customer_id": "C9Z8Y7"}
    entries = state.argument_ids(arguments)
    assert [entry["key"] for entry in entries] == ["customer_id", "order_id"]
    entries = state.argument_ids(arguments, scrub=("A1B2C3D4E5F6",))
    assert [entry["key"] for entry in entries] == ["customer_id"]
    assert state.argument_ids("a plain string A1B2C3D4E5F6") == []


def test_an_id_past_the_end_of_the_preview_is_still_found() -> None:
    arguments = {"note": "x" * 600, "user_id": "sophia_silva_7557"}
    assert "sophia_silva_7557" not in str(state.content(arguments)["preview"])
    user = {"key": "user_id", "h": digest("sophia_silva_7557")}
    assert user in state.argument_ids(arguments)


def test_the_record_holds_hashes_and_never_a_value() -> None:
    entries = of_document({"reservation_id": "NM1VX1", "file_path": "/secret/plan-7.md"})
    text = json.dumps(entries).lower()
    assert "nm1vx1" not in text
    assert "plan-7" not in text
    assert [len(str(entry["h"])) for entry in entries] == [HASH_CHARS, HASH_CHARS]


def test_a_value_has_another_hash_in_another_run() -> None:
    arguments = {"order_id": "A1234"}
    first_run = of_document(arguments, "key-a")
    assert first_run == of_document(arguments, "key-a")
    assert first_run != of_document(arguments, "key-b")
    # A plain hash would let a reader of the record test a guess.
    assert first_run != of_document(arguments)
    assert first_run == state.argument_ids(arguments, secret="key-a")
