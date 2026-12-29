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
        agent=config.Agent(function="acme.agent:answer"),
        tests=[
            config.Test(
                name="order-status",
                question="Where is order 1234?",
                expect=config.Expect(answer=["1234", "shipped"], verify=None),
            ),
            config.Test(
                name="refund",
                question="Refund order 1234",
                expect=config.Expect(answer=[], verify="acme.checks:order_is_refunded"),
            ),
            config.Test(
                name="finishes",
                question="Hello",
                expect=config.Expect(answer=[], verify=None),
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
        (b"\xff", "scrimmage.toml: the file is not UTF-8 text"),
        (None, "scrimmage.toml: cannot read it (No such file or directory)"),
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
    with pytest.raises(ConfigError, match="cannot read it"):
        config.load(tmp_path)
