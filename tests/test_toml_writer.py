"""The mocks scrimmage record writes as TOML. Each value in one must read back unchanged."""

import tomllib
from typing import Any, cast

import pytest

from scrimmage import config, toml_write

FAULT_AS_TEXT = '\n[[test.fault]]\ncall = "tool:get_order"\ndo = "error"'
TEXTS = [
    "",
    "".join(map(chr, range(256))),  # holds every control character, both quotes and a backslash
    "漢🙂\u2028\ufeff",
    '"""',
    "\\u0041",
    "${NAME} $${NAME} $$${ $",
    FAULT_AS_TEXT,
]
KEYS = [*TEXTS, "order_id", "x-y", "9", "with space", "a.b"]


def mock_of(returns: object, **more: object) -> dict[str, object]:
    return {"call": "tool:get_order", "recorded": True, **more, "returns": returns}


def test_every_kind_of_value_reads_back_unchanged() -> None:
    for value in [
        *TEXTS,
        *(0, -1, 2**63 - 1, -(2**63)),
        *(0.5, 3.0, -0.0, 1e100, 1e-7, float("inf"), float("-inf"), float("nan")),
        *(True, False, [], {}),
        [TEXTS, [1, 1.0, True], {"a": [{"b": {}}]}],
        [{"id": number, "names": TEXTS} for number in range(20)],
        {key: {key: [key]} for key in KEYS},
    ]:
        block = toml_write.mock(mock_of(value, args={"value": value}))
        # config.literal reads $${ as ${, as scrimmage record does.
        [mock] = cast(Any, config.literal(tomllib.loads(block)))["test"]["mock"]
        # repr tells 1, 1.0 and True apart, and == does not.
        assert repr(mock["returns"]) == repr(value)
        assert repr(mock["args"]) == repr({"value": value})


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        ({"a": [None]}, "None"),
        (2**63, "64 bits"),
        (-(2**63) - 1, "64 bits"),
        ("\ud800", "surrogate"),
        (b"x", "bytes"),
    ],
)
def test_a_value_toml_cannot_hold_is_refused(value: object, problem: str) -> None:
    with pytest.raises(toml_write.Unwritable, match=problem):
        toml_write.mock(mock_of(value))


def test_a_reply_that_holds_toml_cannot_add_a_fault_or_a_table() -> None:
    team = '[[test]]\nname = "t"\nquestion = "q"\nexpect = ["x"]\n'
    block = toml_write.mock(mock_of(FAULT_AS_TEXT), comments=[FAULT_AS_TEXT])
    [test] = tomllib.loads(team + block)["test"]
    assert set(test) == {"name", "question", "expect", "mock"}
    assert test["mock"] == [mock_of(FAULT_AS_TEXT)]


def test_a_comment_stays_one_line_whatever_it_holds() -> None:
    block = toml_write.mock(mock_of("ok"), comments=["a\nb\rc\u2028d\x00e"])
    assert block.splitlines() == [
        r"# a\nb\rc\u2028d\x00e",
        "[[test.mock]]",
        'call     = "tool:get_order"',
        "recorded = true",
        'returns  = "ok"',
    ]


def test_a_long_table_is_its_own_section_after_the_other_keys() -> None:
    long_table = {f"field_{number}": "x" * 20 for number in range(5)}
    lines = toml_write.mock(mock_of(long_table, args=long_table)).splitlines()
    fields = [f'field_{number} = "{"x" * 20}"' for number in range(5)]
    assert lines == [
        "[[test.mock]]",
        'call     = "tool:get_order"',
        "recorded = true",
        "[test.mock.args]",
        *fields,
        "[test.mock.returns]",
        *fields,
    ]


def test_a_long_list_is_written_one_item_per_line() -> None:
    ids = [f"ORD-{number:05}" for number in range(40)]
    lines = toml_write.mock(mock_of(ids)).splitlines()
    assert lines[3:] == ["returns  = [", *(f'    "{order_id}",' for order_id in ids), "]"]

    short_list = toml_write.mock(mock_of(ids[:3]))
    assert 'returns  = ["ORD-00000", "ORD-00001", "ORD-00002"]\n' in short_list


@pytest.mark.parametrize(
    ("written", "problem"), [('"changed"', "reads back differently"), ('"broken', "cannot read")]
)
def test_a_mock_that_does_not_read_back_the_same_is_never_written(
    written: str, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(toml_write, "string", lambda text: written)
    with pytest.raises(toml_write.WriterBug, match=problem):
        toml_write.mock(mock_of("x"))
