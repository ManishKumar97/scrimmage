"""The comparable values of a call's arguments: what ties a later write to a failed read."""

import json
import posixpath
from typing import cast

import pytest

from scrimmage import linked_values, state
from scrimmage.linked_values import of_document, of_path, of_text


def digest(value: str) -> str:
    return linked_values.digest(value)


def keys_and_hashes(doc: object) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for item in of_document(doc):
        out.setdefault(str(item["key"]), []).append(str(item["h"]))
    return out


@pytest.mark.design("linked_values.id_like")
@pytest.mark.parametrize(
    "key",
    [
        "id",
        "ID",
        "reservation_id",
        "userId",
        "order_number",
        "file_path",
        "path",
        "api_key",
        "uuid",
        "booking_ref",
        "zip_code",
        "locator",
        "confirmation_number",
        "confirmationCode",
    ],
)
def test_a_key_that_names_one_thing_is_id_like(key: str) -> None:
    assert linked_values.id_like(key)


@pytest.mark.design("linked_values.id_like")
@pytest.mark.parametrize("key", ["", "message", "query", "paid", "origin", "amount", "content"])
def test_an_ordinary_key_is_not_id_like(key: str) -> None:
    assert not linked_values.id_like(key)


@pytest.mark.design("linked_values.strings")
def test_a_string_with_a_digit_is_comparable_under_any_key() -> None:
    assert keys_and_hashes({"anything": "NM1VX1"}) == {"anything": [digest("nm1vx1")]}


@pytest.mark.design("linked_values.strings")
def test_a_string_with_no_digit_needs_an_id_like_key() -> None:
    assert keys_and_hashes({"reservation_id": "ABCDEF"}) == {"reservation_id": [digest("abcdef")]}
    assert of_document({"city": "Austin"}) == []


@pytest.mark.design("linked_values.strings")
def test_value_is_normalized_so_case_and_width_do_not_matter() -> None:
    wide = "\uff2e\uff2d\uff11\uff36\uff38\uff11"  # full-width letters and digits, NFKC folds them
    assert of_document({"reservation_id": " nm1vx1 "}) == of_document({"reservation_id": wide})
    assert [i["h"] for i in of_document({"reservation_id": "NM1VX1"})] == [
        i["h"] for i in of_document({"id": "nm1vx1"})
    ]


@pytest.mark.design("linked_values.strings")
@pytest.mark.parametrize(
    "value",
    [
        "abc",  # under 4 characters
        "x" * 201,  # over 200
        "two words 1234",  # whitespace: free text is never split into words
        "2024-05-26",  # a date
        "2024-05-26T10:30:00Z",
        "10:30",  # a time
        "10:30:15+02:00",
    ],
)
def test_a_value_that_is_not_a_thing_is_never_comparable(value: str) -> None:
    assert of_document({"reservation_id": value}) == []


@pytest.mark.design("linked_values.free_text")
def test_free_text_is_never_split_into_tokens() -> None:
    text = "I am on the Paris trip. Please move me to seat 18A and confirm the seat."
    assert of_document({"message": text}) == []
    assert of_document({"confirmation_number": "IR-D204", "new_seat": "18A"}) != []


@pytest.mark.design("linked_values.integers")
def test_an_integer_is_comparable_only_under_an_id_like_key() -> None:
    assert keys_and_hashes({"order_id": 12345}) == {"order_id": [digest("12345")]}
    assert of_document({"amount": 348, "limit": 100, "offset": 0}) == []


@pytest.mark.design("linked_values.integers")
def test_a_bool_or_a_float_is_never_comparable() -> None:
    assert of_document({"order_id": True, "ref_id": 1.5, "other_id": None}) == []


@pytest.mark.design("linked_values.walk")
def test_values_are_found_in_nested_objects_and_lists_under_the_key_above() -> None:
    doc = {"flights": [{"flight_number": "HAT271"}, {"flight_number": "HAT033"}], "ids": ["A1B2C3"]}
    found = keys_and_hashes(doc)
    assert found == {
        "flight_number": [digest("hat271"), digest("hat033")],
        "ids": [digest("a1b2c3")],
    }


@pytest.mark.design("linked_values.walk")
def test_a_value_seen_twice_is_one_entry_and_a_line_is_capped() -> None:
    assert len(of_document({"a_id": "X1234", "b_id": ["X1234", "X1234"]})) == 2
    many = {f"k{i}": f"VALUE{i:04d}" for i in range(100)}
    assert len(of_document(many)) == linked_values.MAX_IDS


@pytest.mark.design("linked_values.walk")
def test_a_deeply_nested_object_is_cut_not_raised() -> None:
    doc: object = {"order_id": "A1234"}
    for _ in range(linked_values.MAX_DEPTH + 10):
        doc = {"x": doc}
    assert of_document(doc) == []
    assert of_text("[" * 100000) == []  # not JSON the parser can hold: no ids, no raise


@pytest.mark.design("linked_values.paths")
def test_a_path_is_normalized_and_names_the_folders_above_it() -> None:
    (item,) = of_document({"file_path": "/Notes//a/../todo.md"})
    assert item["h"] == digest(posixpath.normpath("/notes//a/../todo.md"))
    assert item["up"] == [digest("/notes")]
    assert linked_values.folders("/a/b/c.txt") == ["/a/b", "/a"]
    assert linked_values.folders("/c.txt") == []  # the root is never a folder to link by


@pytest.mark.design("linked_values.paths")
def test_a_read_of_a_folder_has_the_hash_a_file_in_it_lists_above_it() -> None:
    (folder,) = of_document({"path": "/notes"})
    (file,) = of_document({"file_path": "/notes/todo.md"})
    assert folder["h"] in cast("list[object]", file["up"])
    (other,) = of_document({"file_path": "/other/todo.md"})
    assert folder["h"] not in cast("list[object]", other["up"])


@pytest.mark.design("linked_values.redacted")
def test_a_removed_secret_is_never_a_value() -> None:
    doc = {"order_id": "[secret removed]", "token_id": "[removed]", "ref_id": "A1234"}
    assert keys_and_hashes(doc) == {"ref_id": [digest("a1234")]}


@pytest.mark.design("linked_values.redacted")
def test_the_gate_computes_ids_after_secrets_are_removed() -> None:
    args = {"order_id": "A1B2C3D4E5F6", "customer_id": "C9Z8Y7"}
    assert [i["key"] for i in state.argument_ids(args)] == ["customer_id", "order_id"]
    # The plan's own secret values are removed before anything is read, so one that was a
    # value is gone, and the line never holds a hash of it.
    kept = state.argument_ids(args, scrub=("A1B2C3D4E5F6",))
    assert [i["key"] for i in kept] == ["customer_id"]
    assert state.argument_ids("a plain string A1B2C3D4E5F6") == []


@pytest.mark.design("linked_values.whole")
def test_a_550_byte_argument_object_gives_every_id_though_the_preview_cuts_it() -> None:
    args = {
        "cabin": "economy",
        "flights": [{"date": "2024-05-26", "flight_number": "HAT271"}],
        "origin": "ORD",
        "passengers": [
            {"dob": "1957-10-05", "first_name": "Sophia", "last_name": "Silva"},
            {"dob": "2001-04-12", "first_name": "Kevin", "last_name": "Smith"},
        ],
        "payment_methods": [{"amount": 348, "payment_id": "certificate_8045380"}],
        "total_baggages": 0,
        "user_id": "sophia_silva_7557",
        "note": "x" * 120,
    }
    recorded = state.content(args)
    assert cast(int, recorded["bytes"]) > 500 and len(str(recorded["preview"])) == 200
    # The preview stops before payment_id and user_id: only the whole arguments hold them.
    assert "payment_id" not in str(recorded["preview"])
    assert "sophia_silva_7557" not in str(recorded["preview"])
    found = {(i["key"]): i["h"] for i in state.argument_ids(args)}
    assert found["user_id"] == digest("sophia_silva_7557")
    assert found["payment_id"] == digest("certificate_8045380")
    assert found["flight_number"] == digest("hat271")


@pytest.mark.design("linked_values.web")
def test_a_web_path_names_its_segments_that_hold_a_digit() -> None:
    found = of_path("/api/v2/orders/A1234/cancel")
    assert [(i["key"], i["h"]) for i in found] == [("path", digest("a1234"))]
    assert of_path("/api/v2/orders") == []  # v2 names the API, not a thing
    assert of_path("/orders/12") == []  # under 4 characters, as any value
    assert [i["h"] for i in of_path("/orders/12345?page=2")] == [digest("12345")]


@pytest.mark.design("linked_values.no_value")
def test_a_line_holds_hashes_and_key_names_never_a_value() -> None:
    items = of_document({"reservation_id": "NM1VX1", "file_path": "/secret/plan-7.md"})
    text = json.dumps(items)
    assert "NM1VX1" not in text.upper() and "plan-7" not in text
    assert all(len(str(i["h"])) == linked_values.HASH_CHARS for i in items)
