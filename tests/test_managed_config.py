"""The start setting, the command that starts a test copy of a web service.

The runner picks a free port and fills it in as {port}, in start and in service.
"""

import sys
from pathlib import Path

import pytest

from scrimmage import config
from scrimmage.errors import ConfigError

PYTHON = sys.executable
START = f"{PYTHON} serve.py --port {{port}}"
SERVICE = "http://127.0.0.1:{port}/chat"
TEST = '\n[[test]]\nname = "t"\nquestion = "Where is order 1234?"\nexpect = ["shipped"]\n'


def load(tmp_path: Path, text: str, env: dict[str, str] | None = None) -> config.Config:
    path = tmp_path / "scrimmage.toml"
    path.write_text(text)
    return config.load(path, env or {})


def managed(start: str = START, service: str = SERVICE, extra: str = "") -> str:
    return (
        f'[agent]\nstart = {start!r}\nservice = {service!r}\nbody = "{{question}}"\n{extra}{TEST}'
    )


def attached(service: str) -> str:
    """The settings for a service someone else started."""
    return f'[agent]\nservice = "{service}"\nbody = "{{question}}"\n{TEST}'


@pytest.mark.parametrize(
    ("start_words", "started_words"),
    [
        ("-m uvicorn app:app --port {port}", ["-m", "uvicorn", "app:app", "--port", "41234"]),
        ("serve.py --bind=:{port}", ["serve.py", "--bind=:41234"]),
        ("serve.py {{port}} $${port}", ["serve.py", "{41234}", "${port}"]),
        # A value stays one word, and a {port} in it is not filled in.
        ("serve.py {port} --key ${KEY}", ["serve.py", "41234", "--key", "a b {port}"]),
    ],
)
def test_the_port_and_values_are_filled_into_start(
    tmp_path: Path, start_words: str, started_words: list[str]
) -> None:
    agent = load(tmp_path, managed(f"{PYTHON} {start_words}"), {"KEY": "a b {port}"}).agent
    assert config.start_args(agent, 41234) == [PYTHON, *started_words]


@pytest.mark.parametrize(
    ("service", "address"),
    [
        ("http://127.0.0.1:{port}/chat", "http://127.0.0.1:41234/chat"),
        ("http://[::1]:{port}/chat", "http://[::1]:41234/chat"),
        ("http://localhost:{port}/", "http://localhost:41234/"),
        ("http://LOCALHOST:{port}", "http://LOCALHOST:41234"),
        ("http://127.0.0.1:{port}/${PAGE}", "http://127.0.0.1:41234/chat/{port}/x"),
    ],
)
def test_the_port_and_values_are_filled_into_the_address(
    tmp_path: Path, service: str, address: str
) -> None:
    agent = load(tmp_path, managed(service=service), {"PAGE": "chat/{port}/x"}).agent
    assert config.service_url(agent, 41234) == address
    assert config.as_written(agent.service) == service


@pytest.mark.parametrize(
    "service",
    [
        "http://127.0.0.1:8765/chat",
        "http://127.0.0.1:{port}{port}/chat",
        "https://127.0.0.1:{port}/chat",
        "http://127.0.0.2:{port}/chat",
        "http://localhost.example.com:{port}/chat",
        # A host or port from the environment could be another machine.
        "http://${HOST}:{port}/chat",
        "http://127.0.0.1:${PORT}/chat",
    ],
)
def test_with_start_the_address_must_be_this_machine_and_the_port_scrimmage_picks(
    tmp_path: Path, service: str
) -> None:
    with pytest.raises(ConfigError) as error:
        load(tmp_path, managed(service=service), {"HOST": "127.0.0.1", "PORT": "{port}"})
    assert error.value.problems == (
        "[agent] service: with start, must be written as http://127.0.0.1:{port}/path, "
        f"got '{service}'",
    )


def test_a_port_or_question_from_the_environment_does_not_count(tmp_path: Path) -> None:
    with pytest.raises(
        ConfigError, match=r"\[agent\] start: must be a command that holds \{port\}"
    ):
        load(tmp_path, managed(f"{PYTHON} serve.py --port ${{P}}"), {"P": "{port}"})
    command = f'[agent]\ncommand = "python3 bot.py ${{Q}}"\n{TEST}'
    with pytest.raises(ConfigError, match=r"command: must be a command that holds \{question\}"):
        load(tmp_path, command, {"Q": "{question}"})


def test_a_value_in_start_is_removed_from_records_and_messages(tmp_path: Path) -> None:
    secret = "v4lue-from-the-environment"
    text = managed(f"{START} --key ${{KEY}}")
    assert load(tmp_path, text, {"KEY": secret}).scrub == (secret,)

    # This mistake is found after the value was filled in, and its message quotes the value.
    bad_label = text.replace(TEST, f'background_real = ["${{KEY}}"]\n{TEST}')
    with pytest.raises(ConfigError, match=r"background_real 1: must be a label") as error:
        load(tmp_path, bad_label, {"KEY": secret})
    message_holds_secret = secret in str(error.value)
    assert not message_holds_secret


@pytest.mark.parametrize(
    "service",
    ["http://127.0.0.1:${PORT}/chat", "http://localhost/chat", "http://acme-agent:8000/"],
)
def test_without_start_the_address_is_of_a_service_already_running(
    tmp_path: Path, service: str
) -> None:
    agent = load(tmp_path, attached(service), {"PORT": "8765"}).agent
    assert agent.start == ()
    assert agent.service == service.replace("${PORT}", "8765")
    assert config.as_written(agent.service) == service
