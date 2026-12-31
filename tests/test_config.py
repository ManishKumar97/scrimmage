"""Tests of config.py, which reads scrimmage.toml and turns it into the settings of a test."""

from pathlib import Path

import pytest

import config_cases
from scrimmage import config
from scrimmage.errors import ConfigError


def write_and_load(folder: Path, text: str) -> config.Config:
    """Write the text to a scrimmage.toml file, then read it with config.load."""
    path = folder / "scrimmage.toml"
    path.write_text(text)
    return config.load(path)


def test_a_good_file_becomes_the_settings(tmp_path: Path) -> None:
    assert write_and_load(tmp_path, config_cases.GOOD) == config.Config(
        agent=config.Agent(function="acme.agent:answer", timeout_seconds=60),
        environment=config.Environment(setup="acme.fixtures:create_tables"),
        tests=[
            config.Test(
                name="order-status",
                input="Where is order 1234?",
                runs=10,
                min_passes=8,
                setup=None,
                mocks=[
                    config.Mock(
                        "acme.tools:get_order",
                        args={"order_id": "1234"},
                        returns={"status": "shipped"},
                    ),
                    config.Mock("acme.tools:send_email", args={}, returns={"status": "sent"}),
                ],
                faults=[],
                expect=config.Expect(
                    answer_contains=["1234", "shipped"],
                    calls=[
                        config.ExpectedCall(
                            "acme.tools:get_order",
                            args={"order_id": "1234"},
                            returns=None,
                            times=None,
                        ),
                        config.ExpectedCall(
                            "acme.tools:send_email", args={}, returns={"status": "sent"}, times=1
                        ),
                        config.ExpectedCall(
                            "acme.tools:cancel_order", args={}, returns=None, times=0
                        ),
                    ],
                    verify=None,
                ),
            ),
            config.Test(
                name="order-status, but the lookup fails",
                input="Where is order 1234?",
                runs=1,
                min_passes=1,
                setup=None,
                mocks=[],
                faults=[config.Fault("acme.tools:get_order", do="timeout")],
                expect=config.Expect(answer_contains=["could not find"], calls=[], verify=None),
            ),
            config.Test(
                name="refund",
                input={"order_id": "1234", "reason": "damaged"},
                runs=3,
                min_passes=3,
                setup="acme.fixtures:one_open_order",
                mocks=[],
                faults=[],
                expect=config.Expect(
                    answer_contains=[], calls=[], verify="acme.checks:order_is_refunded"
                ),
            ),
            config.Test(
                name="finishes",
                input=None,
                runs=1,
                min_passes=1,
                setup=None,
                mocks=[],
                faults=[],
                expect=config.Expect(answer_contains=[], calls=[], verify=None),
            ),
        ],
        root=tmp_path,
    )


@pytest.mark.parametrize("name", config_cases.BAD)
def test_a_bad_file_gives_a_message_for_each_mistake(tmp_path: Path, name: str) -> None:
    text, messages = config_cases.BAD[name]
    with pytest.raises(ConfigError) as error:
        write_and_load(tmp_path, text)
    assert list(error.value.problems) == messages


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"[agent", "scrimmage.toml: Expected ']'"),
        (b"\xff", "scrimmage.toml: not UTF-8 text"),
        (None, "scrimmage.toml: No such file or directory"),
    ],
    ids=["not TOML", "not text", "no file"],
)
def test_a_file_that_cannot_be_read_says_why(
    tmp_path: Path, content: bytes | None, message: str
) -> None:
    path = tmp_path / "scrimmage.toml"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(ConfigError) as error:
        config.load(path)
    assert str(error.value).startswith(message)


def test_a_folder_in_place_of_the_file_says_why(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Is a directory"):
        config.load(tmp_path)


def test_mocks_for_1_and_for_true_are_different() -> None:
    mocks = [config.Mock("bank:pay", {"urgent": value}, returns="paid") for value in (1, True)]
    expect = config.Expect(answer_contains=[], calls=[], verify=None)
    test = config.Test(
        "t",
        input=None,
        runs=1,
        min_passes=1,
        setup=None,
        mocks=mocks,
        faults=[],
        expect=expect,
    )
    assert config.find_unused_mocks([test]) == []


def test_a_run_may_take_five_minutes_when_nothing_is_set(tmp_path: Path) -> None:
    text = '[agent]\nfunction = "a:b"\n[[test]]\nname = "t"\n'
    assert write_and_load(tmp_path, text).agent.timeout_seconds == 300
