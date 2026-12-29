"""Watches a real scrimmage test and checks where it connects, what it starts and what it sends.

Python reports each connection, process start and http.client send to an audit hook.
The hook is installed in the runner and in every process it starts, agents included.
It starts after Scrimmage's own start-up, which test_security_claims.py checks in the source.
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import ACME, Project
from fakes.openai_server import FakeOpenAI
from scrimmage import protocol

pytestmark = pytest.mark.slow

# Python runs a file named sitecustomize.py at the start of every process.
AUDIT_HOOK = """
import json, os, sys

def write(event):
    with open(os.environ["AUDIT_LOG"], "a") as log:
        log.write(json.dumps(event, default=str) + "\\n")

def hook(name, args):
    if name == "socket.connect":
        write({"event": "connect", "address": args[1]})
    elif name in ("subprocess.Popen", "os.exec", "os.posix_spawn", "os.spawn"):
        write({"event": "process", "command": [name, str(args[0]), *map(str, args[1][1:4])]})
    elif name in ("os.system", "pty.spawn"):
        write({"event": "process", "command": [name, str(args[0])]})
    elif name == "http.client.send":
        write({"event": "send", "data": bytes(args[1]).decode("latin-1")})

sys.addaudithook(hook)
write({
    "event": "start",
    "argv": sys.orig_argv,
    "token": os.environ.get("SCRIMMAGE_TOKEN"),
    "control": os.environ.get("SCRIMMAGE_CONTROL_URL"),
})
"""
# Runs scrimmage test, and logs its token and every request its control server receives.
RUNNER = """
import sys
from scrimmage import protocol, runner
from scrimmage.cli import main
from sitecustomize import write

start_runner = runner.Runner.__init__
check_request = protocol.check_request

def logged_start(self, *args, **kwargs):
    start_runner(self, *args, **kwargs)
    write({"event": "runner", "token": self.token})

def logged_check(token, nonces, method, path, headers, body, now):
    text = str(dict(headers)) + bytes(body).decode("latin-1")
    write({"event": "received", "path": path, "text": text})
    return check_request(token, nonces, method, path, headers, body, now)

runner.Runner.__init__ = logged_start
protocol.check_request = logged_check
sys.exit(main(["test"]))
"""


def test_a_watched_run_talks_only_to_loopback_starts_only_its_program_and_never_sends_the_token(
    project: Project, fake_openai: Callable[..., FakeOpenAI], tmp_path: Path
) -> None:
    model = fake_openai(ACME)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(AUDIT_HOOK)
    log = tmp_path / "audit.jsonl"
    env = {
        **os.environ,
        "PYTHONPATH": str(hooks),
        "AUDIT_LOG": str(log),
        "OPENAI_BASE_URL": model.base_url,
        "OPENAI_API_KEY": "test",
        "ACME_DATABASE_PASSWORD": "env-only-value-7f3a",
    }
    result = subprocess.run(
        [sys.executable, "-c", RUNNER],
        cwd=project.root,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    events = [json.loads(line) for line in log.read_text().splitlines()]

    # Every agent process holds the one token the runner made.
    (token,) = [e["token"] for e in events if e["event"] == "runner"]
    agents = [e for e in events if e["event"] == "start" and e["token"]]
    assert len(token) == 64
    assert {e["token"] for e in agents} == {token}

    # The agents sent signed requests, and none held the token.
    sent = [e["data"] for e in events if e["event"] == "send"]
    assert sum(protocol.SIGNATURE in data for data in sent) >= len(agents)
    assert not [data for data in sent if token in data]

    # Each run's first request asks for its plan, before the hook starts in that process.
    # The control server saw those requests too, and none of its requests held the token.
    received = [e for e in events if e["event"] == "received"]
    plans = [e for e in received if e["path"].startswith("/v1/plans/")]
    runs = [e for e in agents if e["argv"][1:4] == ["-P", "-m", "scrimmage.start"]]
    assert len(received) > len(plans) == len(runs) > 0
    assert not [e for e in received if token in e["text"]]

    # The openai library does not use http.client, so the fake model checks its own requests.
    assert len(model.received) >= len(runs)
    assert not [
        headers
        for headers, body in model.received
        if token in str(headers) or token.encode() in body
    ]

    # Every connection goes to the control server or the fake model, both on this machine.
    allowed = [e["control"].removeprefix("http://") for e in agents]
    allowed.append(model.base_url.removeprefix("http://").removesuffix("/v1"))
    connections = [e["address"] for e in events if e["event"] == "connect"]
    assert connections
    for address in connections:
        assert address[0] == "127.0.0.1"
        assert f"127.0.0.1:{address[1]}" in allowed

    # The runner starts scrimmage-run, which becomes the agent's program.
    started = {tuple(e["command"]) for e in events if e["event"] == "process"}
    program = {
        ("subprocess.Popen", sys.executable, "-P", "-m", "scrimmage.run_command"),
        ("os.exec", sys.executable, "-P", "-m", "scrimmage.start"),
    }
    # The openai library asks for the machine's name with uname.
    assert program <= started <= program | {("subprocess.Popen", "uname", "-p")}

    # No record or log holds the token or the agent's environment.
    files = [path for path in (project.root / "scrimmage-runs").rglob("*") if path.is_file()]
    assert {".jsonl", ".log"} <= {path.suffix for path in files}
    for path in files:
        data = path.read_bytes()
        assert token.encode() not in data, path
        assert b"env-only-value-7f3a" not in data, path
        assert b"ACME_DATABASE_PASSWORD" not in data, path
