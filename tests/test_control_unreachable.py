"""What a service test does when the service cannot reach the runner's control server.

A cluster may still be setting up its routes, so the runner asks again for a while. If that does
not help, it stops with a message that names the fix.
"""

import contextlib
import json
import re
import select
import socket
import threading
import time
from pathlib import Path

import pytest

import test_service
from ports import free_port
from scrimmage import asgi_gate, cli, runner, service_client, tls
from scrimmage.cert import make_certificates
from scrimmage.client import ControlClient
from service_harness import eventually
from test_service import Bench, Forwarder, a_service_runner, bench
from test_service_versions import against, sent_nothing

pytestmark = pytest.mark.slow
__all__ = ["bench"]  # a fixture, used by name

HOST = "127.0.0.1"
TOKEN = "t" * 64
WAITING = "scrimmage: waiting for the service to reach the control server at "
NOTHING_LISTENS = (
    "; nothing listens there, as when a Kubernetes Service has no ready endpoints; check that "
    "the Service's selector matches this runner's pod"
)


class Relay:
    """A port that refuses connections until it is opened, then passes them to another port.
    With no port to pass them to, it takes connections and never answers, as a firewall does."""

    def __init__(self, to_port: int | None = None) -> None:
        self.to_port = to_port
        self.port = free_port()
        self.url = f"http://{HOST}:{self.port}"
        self.listener: socket.socket | None = None
        self.clients: list[socket.socket] = []

    def open(self) -> None:
        self.listener = socket.create_server((HOST, self.port))
        threading.Thread(target=self.accept, args=(self.listener,), daemon=True).start()

    def accept(self, listener: socket.socket) -> None:
        with listener, contextlib.suppress(OSError):  # close() ends the wait with an error
            while True:
                client, _ = listener.accept()
                self.clients.append(client)
                threading.Thread(target=self.serve, args=(client,), daemon=True).start()

    def serve(self, client: socket.socket) -> None:
        with client, contextlib.suppress(OSError):
            if self.to_port is None:
                while client.recv(65536):
                    pass
                return
            with socket.create_connection((HOST, self.to_port)) as server:
                while True:
                    for source in select.select([client, server], [], [])[0]:
                        data = source.recv(65536)
                        if not data:
                            return
                        (server if source is client else client).sendall(data)

    def close(self) -> None:
        for sock in (self.listener, *self.clients):
            if sock is not None:
                with contextlib.suppress(OSError):  # it may be closed already
                    sock.shutdown(socket.SHUT_RDWR)


def seconds_asked(output: str) -> float:
    """How long the runner says it asked."""
    [seconds] = re.findall(r"after ([0-9.]+) s of asking", output)
    return float(seconds)


@pytest.fixture
def ask_often(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner asks again every 0.2 s, not every second."""
    monkeypatch.setattr(runner, "CONTROL_STEP_S", 0.2)


def test_the_ping_reports_its_error_class_on_http_and_https(tmp_path: Path) -> None:
    address = f"{HOST}:{free_port()}"
    ping = ControlClient(f"http://{address}", TOKEN).ping()
    assert (ping["tls"], ping["error"]) == ("none", "ConnectionRefusedError")
    with pytest.raises(service_client.Setup) as stopped:
        service_client.check_control({"control": ping}, "r" * 16, asked_s=30.0)
    message = str(stopped.value)
    start = f"the service cannot reach the control server at http://{address} after 30 s of asking"
    assert message.startswith(start)
    assert message.endswith(NOTHING_LISTENS)

    ca = make_certificates(tmp_path / "pki", ips=(HOST,)).ca
    ping = ControlClient(f"https://{address}", TOKEN, tls.client_context(ca)).ping()
    assert (ping["tls"], ping["error"]) == ("ConnectionRefusedError", "ConnectionRefusedError")


def test_a_service_too_busy_to_ping_is_not_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def must_not_run(*args: object) -> None:
        raise AssertionError("the runner asked again")

    monkeypatch.setattr(service_client, "probe", must_not_run)
    ping = asgi_gate.unreached(ControlClient(f"http://{HOST}:9", TOKEN), "busy")
    probed = service_client.Probed({"control": ping}, service_client.Reply())
    made = a_service_runner(tmp_path, monkeypatch)
    try:
        assert made.control_reached(probed, time.monotonic() + 30) is probed
    finally:
        made.server.server.server_close()


def test_a_ping_refused_at_first_is_asked_again_until_it_is_reached(
    bench: Bench, ask_often: None
) -> None:
    relay = Relay(int(bench.control.rsplit(":", 1)[1]))
    service = bench.start(SCRIMMAGE_CONTROL_URL=relay.url)
    proxy = Forwarder(service.port)
    bench.closers += [relay, proxy]

    def open_after_the_first_probe() -> None:
        eventually(lambda: proxy.seen, within=60)
        time.sleep(2)
        relay.open()

    threading.Thread(target=open_after_the_first_probe, daemon=True).start()
    code, output = bench.test(proxy.port)
    assert code == 0, output + service.text
    assert output.count(f"{WAITING}{relay.url} (nothing listens yet)") == 1
    # Only the probe is sent again. The setup request and the run are sent once.
    kinds = [name.split("-")[0] for name in proxy.seen]
    assert kinds.count("probe") > 2
    assert kinds[-2:] == ["setup", "run"]
    assert set(kinds[:-2]) == {"probe"}


def test_a_ping_refused_for_the_whole_wait_names_the_services_selector(
    bench: Bench, ask_often: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "READY_S", 1.5)
    url = f"http://{HOST}:{free_port()}"
    proxy = Forwarder(bench.start(SCRIMMAGE_CONTROL_URL=url).port)
    bench.closers.append(proxy)
    code, output = bench.test(proxy.port, runs=3)
    assert code == 3, output
    assert f"the service cannot reach the control server at {url} after " in output
    assert f"Connection refused{NOTHING_LISTENS}" in output
    assert len(proxy.seen) >= 3
    assert all(name.startswith("probe-") for name in proxy.seen)
    sent_nothing(bench)


def test_a_ping_that_times_out_for_the_whole_wait_names_a_dropping_policy(
    bench: Bench, ask_often: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "READY_S", 6.0)  # one ping waits 5 s, so there is time for two
    relay = Relay()
    bench.closers.append(relay)
    relay.open()
    code, output = against(bench, control_url=relay.url)
    assert code == 3, output
    assert output.count(f"{WAITING}{relay.url} (nothing answers yet)") == 1
    assert f"the service cannot reach the control server at {relay.url} after " in output
    assert (
        "timed out; nothing answered, as when a NetworkPolicy or a firewall drops the traffic, or "
        "when the control Service has no ready endpoints and an egress policy allows only named "
        f"pods; allow the service's pods to reach this runner on port {relay.port}, and check "
        "that the Service's selector matches this runner's pod"
    ) in output
    assert len(relay.clients) >= 2
    sent_nothing(bench)


def test_a_control_name_that_does_not_resolve_names_the_service(
    bench: Bench, ask_often: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "READY_S", 1.0)
    ca = make_certificates(tmp_path / "pki", ips=(HOST,)).ca
    url = "https://no-such-name.invalid:7700"
    service = bench.start(SCRIMMAGE_CONTROL_URL=url, SCRIMMAGE_CONTROL_CA=str(ca))
    code, output = bench.test(service.port)
    assert code == 3, output
    assert output.count(f"{WAITING}{url} (the name does not resolve yet)") == 1
    assert f"the service cannot reach the control server at {url} after " in output
    assert (
        "; the name no-such-name.invalid does not resolve where the service runs; check the "
        "host in SCRIMMAGE_CONTROL_URL and that the Service is in the service's namespace"
    ) in output
    sent_nothing(bench)


def test_a_certificate_error_is_not_asked_again(
    bench: Bench, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours = make_certificates(tmp_path / "ours", ips=(HOST,))
    theirs = make_certificates(tmp_path / "theirs", ips=(HOST,))
    address = f"{HOST}:{free_port()}"
    lines = f'control = "{address}"\ncontrol_tls = {{cert = "{ours.cert}", key = "{ours.key}"}}\n'
    monkeypatch.setattr(test_service, "FILE", test_service.FILE.replace("EXTRA", f"{lines}EXTRA"))
    service = bench.start(
        SCRIMMAGE_CONTROL_URL=f"https://{address}", SCRIMMAGE_CONTROL_CA=str(theirs.ca)
    )
    proxy = Forwarder(service.port)
    bench.closers.append(proxy)
    code, output = bench.test(proxy.port)
    assert code == 3, output
    assert "certificate verify failed" in output
    assert output.rstrip().endswith("check SCRIMMAGE_CONTROL_CA")
    assert WAITING not in output
    assert "of asking" not in output
    assert len(proxy.seen) == 1
    sent_nothing(bench)


def test_the_probes_wait_and_the_pings_wait_share_one_deadline(
    bench: Bench, ask_often: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service listens after 4 s, and then its ping is refused. The whole wait is 5 s, not 9."""
    monkeypatch.setattr(runner, "READY_S", 5.0)
    service = bench.start(SCRIMMAGE_CONTROL_URL=f"http://{HOST}:{free_port()}")
    relay = Relay(service.port)
    bench.closers.append(relay)
    threading.Timer(4, relay.open).start()
    started = time.monotonic()
    code, output = bench.test(relay.port)
    assert time.monotonic() - started < 7.5
    assert code == 3
    assert "Connection refused" in output
    assert 4.5 <= seconds_asked(output) < 7.5


@pytest.mark.parametrize("command", [["test"], ["check", "--service"]])
def test_a_service_that_stops_answering_during_the_wait_is_named(
    command: list[str], bench: Bench, ask_often: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "READY_S", 20.0)
    service = bench.start(SCRIMMAGE_CONTROL_URL=f"http://{HOST}:{free_port()}")
    relay = Relay(service.port)
    bench.closers.append(relay)
    relay.open()
    settings = bench.root / "service.toml"
    settings.write_text(
        f'[agent]\nservice = "http://{HOST}:{relay.port}/chat"\n'
        'body = {message = "{question}"}\nanswer = "reply"\n'
        f"tools = {json.dumps(test_service.TOOLS.split(','))}\n"
        '[[test]]\nname = "t"\nquestion = "q"\nexpect = ["x"]\n'
    )

    def close_after_two_probes() -> None:
        eventually(lambda: len(relay.clients) >= 2, within=60)
        relay.close()

    threading.Thread(target=close_after_two_probes, daemon=True).start()
    code = cli.main([*command, str(settings)])
    output = "".join(bench.capsys.readouterr())
    assert code == 3
    assert "(then the service stopped answering the probe)" in output
    assert seconds_asked(output) < 10  # it does not wait the whole 20 s
