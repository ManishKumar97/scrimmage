"""The scrimmage cert command, which makes the certificates of the control channel."""

import contextlib
import errno
import ipaddress
import os
import ssl
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

from scrimmage import cli, tls
from scrimmage.cert import CertError, make_certificates

NAME = "host.docker.internal"
IP = "172.17.0.1"


def file_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def load(path: Path) -> x509.Certificate:
    return x509.load_pem_x509_certificate(path.read_bytes())


def ip(address: str) -> x509.IPAddress:
    return x509.IPAddress(ipaddress.ip_address(address))


def network(addresses: str) -> x509.IPAddress:
    return x509.IPAddress(ipaddress.ip_network(addresses))


def key_usage(*allowed: str) -> x509.KeyUsage:
    """What a key may be used for. Everything not listed is forbidden."""
    uses = (
        "digital_signature",
        "content_commitment",
        "key_encipherment",
        "data_encipherment",
        "key_agreement",
        "key_cert_sign",
        "crl_sign",
        "encipher_only",
        "decipher_only",
    )
    return x509.KeyUsage(**{use: use in allowed for use in uses})


def extensions(certificate: x509.Certificate) -> dict[x509.ExtensionType, bool]:
    """Every extension of the certificate, and whether it is critical."""
    return {extension.value: extension.critical for extension in certificate.extensions}


def handshake(ca: Path, cert: Path, key: Path, host: str) -> None:
    """Connect in memory with the settings the service and the runner use."""
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = tls.client_context(ca).wrap_bio(to_client, to_server, server_hostname=host)
    server = tls.server_context(cert, key).wrap_bio(to_server, to_client, server_side=True)
    for _ in range(3):
        for side in (client, server):
            with contextlib.suppress(ssl.SSLWantReadError):
                side.do_handshake()
    # Each of these raises if its side has not finished.
    client.do_handshake()
    server.do_handshake()


@pytest.fixture
def new_keys(monkeypatch: pytest.MonkeyPatch) -> list[ec.EllipticCurvePrivateKey]:
    """Every key made during the test. The authority's key is the first."""
    keys: list[ec.EllipticCurvePrivateKey] = []
    real_generate = ec.generate_private_key

    def generate(curve: ec.EllipticCurve) -> ec.EllipticCurvePrivateKey:
        keys.append(real_generate(curve))
        return keys[-1]

    monkeypatch.setattr(ec, "generate_private_key", generate)
    return keys


def sign_certificate(
    ca_file: Path, ca_key: ec.EllipticCurvePrivateKey, *names: x509.GeneralName
) -> tuple[Path, Path]:
    """Sign a certificate as someone who stole the authority's key would."""
    ca, key, now = load(ca_file), ec.generate_private_key(ec.SECP256R1()), datetime.now(UTC)
    ca_key_id = x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key())
    certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([]))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName(names), critical=True)
        .add_extension(ca_key_id, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    cert_file, key_file = ca_file.with_name("stolen.pem"), ca_file.with_name("stolen.key")
    cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file


def test_the_command_writes_the_files_and_prints_the_lines_to_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["cert", "--ip", IP, "--name", NAME, "--out", "pki"]) == 0

    out = tmp_path / "pki"
    modes = {path.name: file_mode(path) for path in out.iterdir()}
    assert modes == {"ca.pem": 0o644, "server.pem": 0o644, "server.key": 0o600}
    assert file_mode(out) == 0o700

    output = capsys.readouterr()
    assert output.err == ""
    assert output.out.splitlines() == [
        f"scrimmage cert: wrote {out}/ca.pem, {out}/server.pem and {out}/server.key, valid 30 days",
        "the service's environment (in a container, SCRIMMAGE_CONTROL_CA is the path where "
        "ca.pem is mounted there):",
        f"  SCRIMMAGE_CONTROL_URL=https://{NAME}:<port>",
        f"  SCRIMMAGE_CONTROL_CA={out}/ca.pem",
        "the [agent] table of scrimmage.toml (absolute paths, so it works from any folder):",
        f'  control_tls = {{cert = "{out}/server.pem", key = "{out}/server.key"}}',
    ]


def test_the_command_prints_the_address_when_it_is_given_no_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "pki"
    assert cli.main(["cert", "--ip", "fd00::1", "--out", str(out), "--days", "5"]) == 0
    output = capsys.readouterr().out
    assert "SCRIMMAGE_CONTROL_URL=https://[fd00::1]:<port>" in output
    assert "valid 5 days" in output
    server = load(out / "server.pem")
    assert server.not_valid_after_utc - server.not_valid_before_utc == timedelta(days=5, minutes=5)


def test_cert_writes_no_authority_key(tmp_path: Path) -> None:
    files = make_certificates(tmp_path / "pki", names=(NAME,))
    with_keys = [path for path in files.ca.parent.iterdir() if b"PRIVATE KEY" in path.read_bytes()]
    assert with_keys == [files.key]
    key = serialization.load_pem_private_key(files.key.read_bytes(), None)
    assert key.public_key() == load(files.cert).public_key()
    assert key.public_key() != load(files.ca).public_key()


def test_each_certificate_allows_only_what_it_is_for(tmp_path: Path) -> None:
    before = datetime.now(UTC).replace(microsecond=0)
    files = make_certificates(tmp_path / "pki", ips=(IP, "::1"), names=(NAME, "runner.internal"))
    after = datetime.now(UTC)
    ca, server = load(files.ca), load(files.cert)

    ca_key_id = x509.SubjectKeyIdentifier.from_public_key(ca.public_key())
    allowed = [
        x509.DNSName(NAME),
        x509.DNSName("runner.internal"),
        network(f"{IP}/32"),
        network("::1/128"),
    ]
    assert extensions(ca) == {
        x509.BasicConstraints(ca=True, path_length=0): True,
        key_usage("key_cert_sign", "crl_sign"): True,
        x509.NameConstraints(permitted_subtrees=allowed, excluded_subtrees=None): True,
        ca_key_id: False,
    }
    assert extensions(server) == {
        x509.BasicConstraints(ca=False, path_length=None): True,
        key_usage("digital_signature"): True,
        x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]): False,
        x509.SubjectAlternativeName(
            [x509.DNSName(NAME), x509.DNSName("runner.internal"), ip(IP), ip("::1")]
        ): False,
        x509.SubjectKeyIdentifier.from_public_key(server.public_key()): False,
        x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_key_id): False,
    }

    ca.verify_directly_issued_by(ca)
    server.verify_directly_issued_by(ca)
    assert server.subject != ca.subject
    for certificate in (ca, server):
        public_key = certificate.public_key()
        assert isinstance(public_key, ec.EllipticCurvePublicKey)
        assert isinstance(public_key.curve, ec.SECP256R1)
        assert isinstance(certificate.signature_hash_algorithm, hashes.SHA256)
        # Valid from five minutes ago, for a service whose clock is a little behind.
        start = certificate.not_valid_before_utc
        assert before <= start + timedelta(minutes=5) <= after
        assert certificate.not_valid_after_utc == start + timedelta(days=30, minutes=5)


def test_the_server_certificate_is_trusted_for_its_own_names_only(tmp_path: Path) -> None:
    files = make_certificates(tmp_path / "pki", ips=(IP,), names=(NAME,))
    handshake(files.ca, files.cert, files.key, NAME)
    handshake(files.ca, files.cert, files.key, IP)
    with pytest.raises(ssl.SSLCertVerificationError, match="Hostname mismatch"):
        handshake(files.ca, files.cert, files.key, "other.internal")


def test_the_authority_is_name_constrained_to_the_given_names_and_their_subdomains(
    tmp_path: Path, new_keys: list[ec.EllipticCurvePrivateKey]
) -> None:
    ca = make_certificates(tmp_path / "pki", ips=(IP,), names=(NAME,)).ca
    ca_key = new_keys[0]
    subdomain = f"a.{NAME}"
    handshake(ca, *sign_certificate(ca, ca_key, x509.DNSName(subdomain)), subdomain)
    handshake(ca, *sign_certificate(ca, ca_key, ip(IP)), IP)

    for names, host in (
        ([x509.DNSName("other.internal")], "other.internal"),
        ([x509.DNSName(f"evil{NAME}")], f"evil{NAME}"),
        ([ip("172.17.0.2")], "172.17.0.2"),
        # One allowed name does not excuse another.
        ([x509.DNSName(subdomain), x509.DNSName("other.internal")], subdomain),
    ):
        with pytest.raises(ssl.SSLCertVerificationError, match="permitted subtree violation"):
            handshake(ca, *sign_certificate(ca, ca_key, *names), host)


def test_an_authority_of_names_alone_refuses_every_address(
    tmp_path: Path, new_keys: list[ec.EllipticCurvePrivateKey]
) -> None:
    """A list of allowed names does not limit addresses, so without --ip all are excluded."""
    files = make_certificates(tmp_path / "pki", names=("scrimmage",))
    handshake(files.ca, files.cert, files.key, "scrimmage")
    for address in ("10.96.0.10", "fd00::1"):
        with pytest.raises(ssl.SSLCertVerificationError, match="excluded subtree violation"):
            handshake(files.ca, *sign_certificate(files.ca, new_keys[0], ip(address)), address)

    constraints = load(files.ca).extensions.get_extension_for_class(x509.NameConstraints).value
    assert constraints.excluded_subtrees == [network("0.0.0.0/0"), network("::/0")]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ([], "give at least one --ip or --name"),
        (["--name=*.docker.internal"], "not a host name"),
        (["--name=docker.internal."], "not a host name"),
        (["--name=-a.internal"], "not a host name"),
        (["--name=a-.internal"], "not a host name"),
        (["--name=h\u00e9.internal"], "not a host name"),
        ([f"--name={'a' * 64}.internal"], "not a host name"),
        ([f"--name={'a.' * 126}ab"], "not a host name"),
        (["--ip=172.17.0"], "not an IP address"),
        (["--ip=0.0.0.0"], "unspecified address"),
        (["--ip=::"], "unspecified address"),
        (["--ip=fe80::1%eth0"], "scope id"),
        ([f"--name={NAME}", "--days=0"], "must be from 1 to 397"),
        ([f"--name={NAME}", "--days=398"], "must be from 1 to 397"),
    ],
)
def test_the_command_refuses_what_a_certificate_should_not_carry(
    options: list[str], message: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "pki"
    assert cli.main(["cert", *options, "--out", str(out)]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert message in output.err
    assert not out.exists()


def test_the_longest_names_and_days_are_accepted(tmp_path: Path) -> None:
    longest_label, longest_name = f"{'a' * 63}.b-c.internal", f"{'a.' * 126}a"
    files = make_certificates(tmp_path / "pki", names=(longest_label, longest_name), days=397)
    assert files.cert.exists()


def test_an_existing_folder_is_left_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, link = tmp_path / "folder", tmp_path / "link"
    folder.mkdir()
    (folder / "keep").write_text("mine")
    link.symlink_to(folder)
    for out in (folder, link):
        assert cli.main(["cert", "--ip", IP, "--out", str(out)]) == 2
        message = f"scrimmage: {out} already exists; give a new folder, or remove it first\n"
        assert capsys.readouterr().err == message
        assert [path.name for path in folder.iterdir()] == ["keep"]


def test_a_failed_write_removes_the_folder_it_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(fd: int, mode: int) -> None:
        raise OSError(errno.EIO, "disk gone")

    monkeypatch.setattr(os, "fchmod", fail)
    with pytest.raises(CertError, match=r"cannot write .*disk gone"):
        make_certificates(tmp_path / "pki", ips=(IP,))
    assert not (tmp_path / "pki").exists()


def test_a_folder_that_appears_at_the_last_moment_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "pki"
    real_mkdir = Path.mkdir

    def someone_else_is_first(path: Path, mode: int) -> None:
        real_mkdir(path, mode)
        (path / "keep").write_text("mine")
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(Path, "mkdir", someone_else_is_first)
    with pytest.raises(CertError, match=r"cannot create .*denied"):
        make_certificates(out, ips=(IP,))
    assert (out / "keep").read_text() == "mine"


def test_without_the_cert_extra_the_command_says_how_to_install_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in list(sys.modules):
        if name.split(".")[0] == "cryptography":
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "cryptography", None)  # makes the import fail
    assert cli.main(["cert", "--ip", IP, "--out", str(tmp_path / "pki")]) == 2
    message = (
        "scrimmage: scrimmage cert needs the cert extra; "
        'install it with: pip install "scrimmage[cert]"\n'
    )
    assert capsys.readouterr().err == message
    assert not (tmp_path / "pki").exists()
