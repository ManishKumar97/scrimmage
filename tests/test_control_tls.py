"""TLS between a service under test and the runner's control server."""

import asyncio
import base64
import contextlib
import http.client
import io
import ipaddress
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import test_service
from ports import free_port
from scrimmage import asgi_gate, bootstrap, cli, config, control, protocol, runner, tls
from scrimmage.cert import CertFiles, make_certificates
from scrimmage.client import ControlClient, ControlError
from scrimmage.control import ControlServer
from scrimmage.records import RecordStore
from service_harness import Service, drive, eventually
from test_service import Bench, bench

__all__ = ["bench"]  # a fixture, used by name

TOKEN = secrets.token_hex(32)
RUN = "run-0123456789ab"
HOST = "127.0.0.1"
REMOTE_URL = "https://172.17.0.1:8766"
MIB = 1024 * 1024

SETTINGS = """[agent]
service = "http://127.0.0.1:9/chat"
body = {{message = "{{question}}"}}
answer = "reply"
{extra}

[[test]]
name = "t"
question = "q"
expect = ["x"]
"""
TLS_LINE = 'control_tls = {cert = "pki/server.pem", key = "pki/server.key"}'

StartServer = Callable[..., ControlServer]


def pki(tmp_path: Path, name: str = "pki") -> CertFiles:
    return make_certificates(tmp_path / name, ips=(HOST,), names=("control.test",))


def forge(
    folder: Path,
    *,
    start: timedelta = timedelta(minutes=-5),
    end: timedelta = timedelta(days=1),
    critical: bool = True,
    with_key_id: bool = True,
) -> CertFiles:
    """Make certificates that scrimmage cert never makes. The defaults make a valid pair."""
    now = datetime.now(UTC)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "forged authority")])

    def certificate(
        subject: x509.Name, public_key: ec.EllipticCurvePublicKey
    ) -> x509.CertificateBuilder:
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_name)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now + start)
            .not_valid_after(now + end)
        )

    ca_usage = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
    ca = (
        certificate(ca_name, ca_key.public_key())
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=critical)
        .add_extension(ca_usage, critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    server = certificate(x509.Name([]), key.public_key()).add_extension(
        x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(HOST))]), critical=True
    )
    if with_key_id:
        server = server.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )

    folder.mkdir()
    files = CertFiles(folder / "ca.pem", folder / "server.pem", folder / "server.key")
    pem = serialization.Encoding.PEM
    files.ca.write_bytes(ca.public_bytes(pem))
    files.cert.write_bytes(server.sign(ca_key, hashes.SHA256()).public_bytes(pem))
    files.key.write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    files.key.chmod(0o600)
    return files


@pytest.fixture
def files(tmp_path: Path) -> CertFiles:
    return pki(tmp_path)


@pytest.fixture
def start_server(tmp_path: Path) -> Iterator[StartServer]:
    """Start control servers on loopback that speak TLS, and stop them after the test."""
    servers: list[ControlServer] = []

    def start(files: CertFiles, context: ssl.SSLContext | None = None) -> ControlServer:
        context = context or tls.server_context(files.cert, files.key)
        store = RecordStore(tmp_path / f"records-{len(servers)}")
        server = ControlServer(TOKEN, store, tls=context)
        server.start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.stop()


@pytest.fixture
def server(files: CertFiles, start_server: StartServer) -> ControlServer:
    server = start_server(files)
    server.open_run(RUN, "baseline", {"run": RUN}, service=True)
    return server


def port_of(server: ControlServer) -> int:
    return int(server.server.server_address[1])


def client_of(server: ControlServer, ca: Path, token: str = TOKEN) -> ControlClient:
    return ControlClient(server.url, token, tls.client_context(ca))


def connection_error(server: ControlServer, context: ssl.SSLContext, host: str = HOST) -> object:
    """The error a service meets when it connects with these TLS settings, or None."""
    return ControlClient(f"https://{host}:{port_of(server)}", TOKEN, context).ping()["error"]


# The settings in scrimmage.toml


def write_settings(tmp_path: Path, extra: str) -> Path:
    path = tmp_path / "scrimmage.toml"
    path.write_text(SETTINGS.format(extra=extra))
    return path


def check(path: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = cli.main(["check", str(path)])
    return code, capsys.readouterr().err


@pytest.mark.parametrize("address", ["172.17.0.1:8766", "[fd00::1]:8766"])
def test_control_beyond_loopback_without_control_tls_is_exit_2(
    address: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, error = check(write_settings(tmp_path, f'control = "{address}"'), capsys)
    assert code == 2
    assert "Add control_tls with a certificate from scrimmage cert" in error
    path = write_settings(tmp_path, f'control = "{address}"\n{TLS_LINE}')
    assert check(path, capsys) == (0, "")


def test_control_tls_without_control_is_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, error = check(write_settings(tmp_path, TLS_LINE), capsys)
    assert code == 2
    assert "control_tls works only with service and control" in error


def test_control_on_loopback_needs_no_certificate_and_may_have_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check(write_settings(tmp_path, 'control = "127.0.0.1:8766"'), capsys) == (0, "")
    path = write_settings(tmp_path, f'control = "[::1]:8766"\n{TLS_LINE}')
    assert check(path, capsys) == (0, "")


@pytest.mark.parametrize("address", ["0.0.0.0:8766", "[::]:8766", "[::ffff:0.0.0.0]:8766"])
def test_control_on_an_unspecified_address_is_refused(
    address: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_settings(tmp_path, f'control = "{address}"\n{TLS_LINE}')
    code, error = check(path, capsys)
    assert code == 2
    assert "must be one IP address of this machine" in error


@pytest.mark.parametrize(
    "address", ["localhost:8766", "172.17.0.1", "172.17.0.1:0", "172.17.0.1:65536"]
)
def test_control_must_be_an_ip_literal(
    address: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_settings(tmp_path, f'control = "{address}"\n{TLS_LINE}')
    code, error = check(path, capsys)
    assert code == 2
    assert "must be one IP address of this machine and a port" in error


def test_control_reads_a_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTROL_PORT", "8766")
    path = write_settings(tmp_path, 'control = "127.0.0.1:${CONTROL_PORT}"')
    assert config.load(path).agent.control == "127.0.0.1:8766"


# The runner starts only with a private key and a valid certificate


def runner_file(tmp_path: Path, cert: Path, key: Path) -> Path:
    """Write the runner's token, and settings that use this certificate and key."""
    token = tmp_path / "token"
    token.write_text(TOKEN)
    token.chmod(0o600)
    return write_settings(
        tmp_path,
        f'control = "{HOST}:{free_port()}"\ncontrol_tls = {{cert = "{cert}", key = "{key}"}}',
    )


def run_test(
    path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str]:
    monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", str(path.with_name("token")))
    code = cli.main(["test", str(path)])
    return code, capsys.readouterr().err


def test_a_control_key_not_0600_is_exit_2(
    files: CertFiles,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    files.key.chmod(0o644)
    code, error = run_test(runner_file(tmp_path, files.cert, files.key), monkeypatch, capsys)
    assert code == 2
    assert "has mode 644; it must be 600" in error


def test_a_key_swapped_after_its_mode_was_checked_is_exit_2(
    files: CertFiles,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    other = pki(tmp_path, "other")
    real_context = tls.server_context

    def load_then_swap(cert: Path, key: Path) -> ssl.SSLContext:
        context = real_context(cert, key)
        other.key.replace(key)
        return context

    monkeypatch.setattr(tls, "server_context", load_then_swap)
    code, error = run_test(runner_file(tmp_path, files.cert, files.key), monkeypatch, capsys)
    assert code == 2
    assert "changed while it was read" in error


def test_an_expired_or_mismatched_certificate_is_exit_2_at_start(
    files: CertFiles,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    expired = forge(tmp_path / "expired", start=timedelta(days=-9), end=timedelta(days=-2))
    early = forge(tmp_path / "early", start=timedelta(days=2), end=timedelta(days=9))
    for cert, key, message in (
        (expired.cert, expired.key, "certificate has expired"),
        (early.cert, early.key, "certificate is not yet valid"),
        (files.cert, expired.key, "cannot be used together"),
        (tmp_path / "missing.pem", files.key, "cannot read the certificate or key"),
    ):
        code, error = run_test(runner_file(tmp_path, cert, key), monkeypatch, capsys)
        assert code == 2
        assert "scrimmage: control_tls: " in error
        assert message in error


# The service trusts one authority, for the right address, over TLS 1.3


async def app_that_must_not_run(scope: Any, receive: Any, send: Any) -> None:
    raise AssertionError("a run without a plan reached the app")


def test_the_sdk_refuses_a_certificate_not_from_the_given_authority(
    files: CertFiles, tmp_path: Path, start_server: StartServer
) -> None:
    others = pki(tmp_path, "others")
    server = start_server(others)
    assert connection_error(server, tls.client_context(files.ca)) == "SSLCertVerificationError"
    eventually(lambda: server.stats.tls_failed == {"unknown ca": 1})
    assert connection_error(server, tls.client_context(others.ca)) is None

    service = Service(
        tmp_path / "service",
        server_tls=tls.server_context(others.cert, others.key),
        client_tls=tls.client_context(files.ca),
    )
    with contextlib.closing(service):
        headers = [service.header(service.open())]
        reply = asyncio.run(drive(asgi_gate.Entry(app_that_must_not_run), headers=headers))
    assert reply.status == 503
    assert reply.headers["x-scrimmage-error"] == "plan-unavailable"


@pytest.mark.parametrize(
    "variable", ["SSL_CERT_FILE", pytest.param("SSL_CERT_DIR", marks=pytest.mark.slow)]
)
def test_the_sdk_refuses_a_public_authority_and_never_loads_the_system_store(
    variable: str,
    files: CertFiles,
    tmp_path: Path,
    start_server: StartServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Its name differs from the given authority's, or OpenSSL would not look in the folder.
    public = forge(tmp_path / "public")
    store = public.ca
    if variable == "SSL_CERT_DIR":
        store = tmp_path / "store"
        store.mkdir()
        shutil.copy(public.ca, store)
        subprocess.run(["openssl", "rehash", store], check=True)
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing"))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "missing"))
    monkeypatch.setenv(variable, str(store))
    server = start_server(public)
    assert connection_error(server, ssl.create_default_context()) is None
    assert connection_error(server, tls.client_context(files.ca)) == "SSLCertVerificationError"


def test_the_sdk_refuses_a_certificate_for_another_name(
    files: CertFiles, server: ControlServer
) -> None:
    context = tls.client_context(files.ca)
    assert connection_error(server, context, "localhost") == "SSLCertVerificationError"
    assert connection_error(server, context, HOST) is None


def test_the_sdk_refuses_tls_1_2(files: CertFiles, start_server: StartServer) -> None:
    old = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    old.maximum_version = ssl.TLSVersion.TLSv1_2
    old.load_cert_chain(files.cert, files.key)
    context = tls.client_context(files.ca)
    assert connection_error(start_server(files, old), context) == "SSLError"
    assert connection_error(start_server(files), context) is None


@pytest.mark.parametrize(
    "flaw",
    [{"critical": False}, {"with_key_id": False}],
    ids=["authority basic constraints not critical", "server certificate without a key id"],
)
def test_the_sdk_refuses_an_authority_that_only_strict_mode_rejects(
    flaw: dict[str, Any], tmp_path: Path, start_server: StartServer
) -> None:
    sound = forge(tmp_path / "sound")
    assert connection_error(start_server(sound), tls.client_context(sound.ca)) is None

    flawed = forge(tmp_path / "flawed", **flaw)
    server = start_server(flawed)
    context = tls.client_context(flawed.ca)
    assert connection_error(server, context) == "SSLCertVerificationError"
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    assert connection_error(server, context) is None


# What stops the service at its start


@pytest.fixture
def service_stop_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real stop would end the test process."""

    def stop(message: str) -> NoReturn:
        raise RuntimeError(message)

    monkeypatch.setattr(bootstrap, "service_stop", stop)


def test_http_beyond_loopback_stops_the_service_naming_https(service_stop_raises: None) -> None:
    for url in ("http://172.17.0.1:8766", "http://control.test:8766"):
        with pytest.raises(RuntimeError, match=r"https://host:port.*SCRIMMAGE_CONTROL_CA"):
            bootstrap.control_context(url)
    for url in ("http://127.0.0.1:8766", "http://localhost:8766"):
        assert bootstrap.control_context(url) is None


def test_https_without_scrimmage_control_ca_stops_the_service_naming_it(
    tmp_path: Path, service_stop_raises: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SCRIMMAGE_CONTROL_CA", raising=False)
    with pytest.raises(RuntimeError, match="SCRIMMAGE_CONTROL_CA must name"):
        bootstrap.control_context(REMOTE_URL)
    with pytest.raises(RuntimeError, match=r"must be http://127\.0\.0\.1:port"):
        bootstrap.control_context("ftp://172.17.0.1:8766")

    ca = tmp_path / "ca.pem"
    monkeypatch.setenv("SCRIMMAGE_CONTROL_CA", str(ca))
    with pytest.raises(RuntimeError, match=r"SCRIMMAGE_CONTROL_CA: .*cannot be read"):
        bootstrap.control_context(REMOTE_URL)
    ca.write_text("not a certificate")
    with pytest.raises(RuntimeError, match="holds 0 certificates"):
        bootstrap.control_context(REMOTE_URL)


def test_a_ca_file_with_two_certificates_stops_the_service(
    files: CertFiles, tmp_path: Path, service_stop_raises: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCRIMMAGE_CONTROL_CA", str(files.ca))
    assert bootstrap.control_context(REMOTE_URL) is not None
    files.ca.write_bytes(files.ca.read_bytes() + pki(tmp_path, "other").ca.read_bytes())
    with pytest.raises(RuntimeError, match="holds 2 certificates"):
        bootstrap.control_context(REMOTE_URL)


def test_a_token_file_owned_by_another_uid_names_the_user_setting(
    tmp_path: Path, service_stop_raises: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = tmp_path / "token"
    token.write_text(TOKEN)
    token.chmod(0o600)
    assert bootstrap.read_token_file(str(token)) == TOKEN
    owner, other = os.getuid(), os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: other)
    message = (
        f"the token file is owned by uid {owner} and this process runs as uid {other}; "
        "in Docker, set user: to the file owner's uid and gid"
    )
    with pytest.raises(RuntimeError, match=message):
        bootstrap.read_token_file(str(token))


# Every request goes through TLS and is still signed


def test_every_control_request_kind_goes_through_the_tls_connection(
    files: CertFiles, server: ControlServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: set[tuple[str, str]] = set()
    real_request = http.client.HTTPConnection.request

    def request(
        connection: http.client.HTTPConnection, method: str, url: str, **options: Any
    ) -> None:
        sent.add((type(connection).__name__, f"{method} {url}"))
        real_request(connection, method, url, **options)

    monkeypatch.setattr(http.client.HTTPConnection, "request", request)
    client = client_of(server, files.ca)
    assert client.ping()["reached"] is True
    assert client.claim(RUN, {"pid": 1}) is not None
    with pytest.raises(ControlError, match="service_run"):
        client.fetch_plan(RUN)
    reservation = client.reserve(RUN, 0.01)
    payloads: dict[str, object] = {
        "/v1/budget/settle": {"reservation": reservation, "usd": 0.005},
        "/v1/records": {"run": RUN, "lines": [], "dropped": 0},
        "/v1/blobs": {"run": RUN, "sha256": protocol.digest(b"x"), "data": "eA=="},
    }
    for path, payload in payloads.items():
        assert client.request("POST", path, payload)[0] == 200
    client.release(7)
    client.abandoned(RUN)
    requests = (
        "POST /v1/ping",
        "POST /v1/claims",
        f"GET /v1/plans/{RUN}",
        "POST /v1/budget/reserve",
        "POST /v1/budget/settle",
        "POST /v1/records",
        "POST /v1/blobs",
        "POST /v1/budget/release",
        "POST /v1/abandoned",
    )
    assert sent == {("HTTPSConnection", request) for request in requests}


def send_with_wrong_token(
    server: ControlServer, ca: Path, method: str, path: str, content_length: int = 0
) -> tuple[int, Any]:
    """Send only the headers of a request and return the status and the reply."""
    headers = protocol.request_headers("x" * 64, method, path, b"", time.time())
    headers["Content-Length"] = str(content_length)
    connection = http.client.HTTPSConnection(
        HOST, port_of(server), timeout=5, context=tls.client_context(ca)
    )
    with contextlib.closing(connection):
        connection.request(method, path, headers=headers)
        reply = connection.getresponse()
        return reply.status, json.loads(reply.read())


def test_over_tls_the_hmac_stays_on_the_request_and_on_the_reply(
    files: CertFiles, server: ControlServer
) -> None:
    reply = send_with_wrong_token(server, files.ca, "GET", f"/v1/plans/{RUN}")
    assert reply == (401, {"error": "bad_signature"})
    with pytest.raises(ControlError, match="not signed for this request"):
        client_of(server, files.ca, token=secrets.token_hex(32)).fetch_plan(RUN)
    assert client_of(server, files.ca).claim(RUN, {"pid": 1}) is not None


# A slow or broken client cannot hold the server


@pytest.fixture
def short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fifth of the real limits."""
    monkeypatch.setattr(control, "READ_TIMEOUT_S", 2.0)
    monkeypatch.setattr(control, "REQUEST_DEADLINE_S", 3.0)


def test_a_stalled_handshake_does_not_block_a_second_client_and_is_cut_at_the_deadline(
    files: CertFiles, server: ControlServer, short_timeouts: None
) -> None:
    started = time.monotonic()
    with socket.create_connection((HOST, port_of(server)), timeout=5) as stalled:
        assert connection_error(server, tls.client_context(files.ca)) is None
        assert time.monotonic() - started < 1
        with contextlib.suppress(ConnectionResetError):
            assert stalled.recv(1) == b""
    assert time.monotonic() - started < control.REQUEST_DEADLINE_S + 1
    assert server.stats.connections_cut == 1


def test_a_slow_drip_is_cut_at_the_whole_request_deadline(
    files: CertFiles, server: ControlServer, short_timeouts: None
) -> None:
    raw = socket.create_connection((HOST, port_of(server)))
    with tls.client_context(files.ca).wrap_socket(raw, server_hostname=HOST) as connection:
        # One byte a second is faster than the read timeout, so only the deadline can cut it.
        connection.settimeout(1)
        started = time.monotonic()
        for byte in b"POST /v1":
            try:
                connection.sendall(bytes([byte]))
                if connection.recv(1) == b"":
                    break
            except TimeoutError:
                continue
            except OSError:
                break
        seconds = time.monotonic() - started
    assert seconds < control.REQUEST_DEADLINE_S + 1.5
    assert server.stats.connections_cut == 1


def test_an_unsigned_large_body_is_refused_before_it_is_read(
    files: CertFiles, server: ControlServer
) -> None:
    # The body is never sent, so a server that waited for it would not answer.
    reply = send_with_wrong_token(server, files.ca, "POST", "/v1/blobs", content_length=14 * MIB)
    assert reply == (401, {"error": "bad_signature"})

    data = os.urandom(5 * MIB)
    blob = {"run": RUN, "sha256": protocol.digest(data), "data": base64.b64encode(data).decode()}
    assert client_of(server, files.ca).request("POST", "/v1/blobs", blob)[0] == 200


def test_tls_failures_are_counted_by_reason_and_print_no_traceback(
    files: CertFiles, server: ControlServer, capfd: pytest.CaptureFixture[str]
) -> None:
    with socket.create_connection((HOST, port_of(server)), timeout=5) as plain:
        plain.sendall(b"GET /v1/plans/x HTTP/1.1\r\nHost: x\r\n\r\n")
        with contextlib.suppress(OSError):
            plain.recv(1024)

    old = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    old.maximum_version = ssl.TLSVersion.TLSv1_2
    old.load_verify_locations(cafile=files.ca)
    assert connection_error(server, old) == "SSLError"

    eventually(lambda: sum(server.stats.tls_failed.values()) == 2)
    assert len(server.stats.tls_failed) == 2
    assert server.stats.tls_failed["unsupported protocol"] == 1
    assert capfd.readouterr().err == ""


def test_the_report_counts_runs_sent_and_claims_received(
    files: CertFiles, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short_timeouts: None
) -> None:
    path = runner_file(tmp_path, files.cert, files.key)
    monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", str(tmp_path / "token"))
    made = runner.Runner(config.load(path))
    made.server.start()
    silent_clients: list[socket.socket] = []
    try:
        for _ in range(control.MAX_CONNECTIONS):
            silent_clients.append(socket.create_connection((HOST, port_of(made.server))))
        eventually(lambda: made.server.stats.connections_cut == control.MAX_CONNECTIONS, 20)
        for _ in range(3):  # no service listens, so no run is claimed
            made.send("run-0123456789ab.00", "q")
    finally:
        for client in silent_clients:
            client.close()
        made.server.stop()

    report = runner.build_report(made.config, [], made.folder, made)
    output = io.StringIO()
    runner.print_report(report, output)
    assert "control server: runs sent 3, claims received 0" in output.getvalue()
    assert f"{control.MAX_CONNECTIONS} connections cut by the timeouts" in output.getvalue()
    document = runner.report_json(report)
    assert document["runs_sent"] == 3
    assert document["claims_received"] == 0
    assert document["control_cut"] == control.MAX_CONNECTIONS
    assert document["control_tls_failed"] == {}


@pytest.mark.slow
def test_a_full_s7a_run_works_over_tls_on_loopback(
    bench: Bench, files: CertFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Four parallel runs against a service with four workers."""
    address = f"{HOST}:{free_port()}"
    lines = f'control = "{address}"\ncontrol_tls = {{cert = "{files.cert}", key = "{files.key}"}}\n'
    monkeypatch.setattr(test_service, "FILE", test_service.FILE.replace("EXTRA", f"{lines}EXTRA"))
    service = bench.start(
        workers=4,
        SCRIMMAGE_CONTROL_URL=f"https://{address}",
        SCRIMMAGE_CONTROL_CA=str(files.ca),
    )
    assert len(set(service.workers())) == 4
    code, output = bench.test(service.port, runs=4, parallel=4)
    assert code == 0, output
    # The setup request and the four runs each claimed their plan.
    assert "control server: runs sent 5, claims received 5" in output
    records = list((bench.root / "scrimmage-runs").glob("*/*.jsonl"))
    assert sum(path.stem.startswith("run-") for path in records) == 4
    for path in records:
        entries = [json.loads(line) for line in path.read_text().splitlines()]
        assert {(entry["run"], entry["test"]) for entry in entries} == {(path.stem, "order-status")}
