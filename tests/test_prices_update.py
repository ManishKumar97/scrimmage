"""Tests of `scrimmage prices update`, against a price server on this machine."""

import contextlib
import http.server
import socket
import ssl
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from scrimmage import cli, prices_update
from scrimmage.cert import make_certificates

UPDATE = ["prices", "update"]
RUNS = Path("scrimmage-runs")
TEAM_FILE = RUNS / "prices.toml"
SECTION = '[openai]\nurl = "https://example.test"\nas_of = "2026-12-15"\n'
GPT_41 = '[openai.models."gpt-4.1"]\n'
PRICES = SECTION + GPT_41 + "input = 2.25\noutput = 8\n"
OK = b"HTTP/1.1 200 OK\r\n\r\n"


@dataclass
class PriceServer:
    port: int
    reply: list[bytes]
    pause: float = 0  # seconds after each part of the reply
    requests: list[dict[str, str]] = field(default_factory=list[dict[str, str]])


@pytest.fixture
def price_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[PriceServer]:
    """Point the command at a local HTTPS server and run it in an empty folder."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            fake.requests.append(dict(self.headers))
            with contextlib.suppress(OSError):  # the command may hang up early
                for part in fake.reply:
                    self.wfile.write(part)
                    time.sleep(fake.pause)

    files = make_certificates(tmp_path / "certs", ips=("127.0.0.1",), names=("localhost",))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "certs" / "server.pem", tmp_path / "certs" / "server.key")
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    fake = PriceServer(server.server_port, [OK, PRICES.encode()])

    monkeypatch.setattr(prices_update, "CAFILE", str(files.ca))
    monkeypatch.setattr(prices_update, "URL", f"https://127.0.0.1:{fake.port}/prices.toml")
    folder = tmp_path / "project"
    folder.mkdir()
    monkeypatch.chdir(folder)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    server.server_close()
    thread.join()


# Updates that work.


def test_the_first_update_writes_the_file_beside_the_named_test_file(
    price_server: PriceServer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "other"
    folder.mkdir()
    assert cli.main([*UPDATE, str(folder / "scrimmage.toml")]) == 0
    output = capsys.readouterr().out
    assert output.startswith("compared with the shipped prices.toml\n")
    assert "  changed gpt-4.1: " in output
    assert "input 2 to 2.25" in output
    assert output.endswith("wrote scrimmage-runs/prices.toml\n")

    runs = folder / RUNS
    assert {path.name: path.read_text() for path in runs.iterdir()} == {
        "prices.toml": PRICES,
        ".gitignore": "*\n",
    }
    assert runs.stat().st_mode & 0o777 == 0o700


def test_the_request_says_nothing_about_the_user(price_server: PriceServer) -> None:
    assert cli.main(UPDATE) == 0
    [headers] = price_server.requests
    assert headers.pop("User-Agent").startswith("Python-urllib/")
    assert headers == {
        "Host": f"127.0.0.1:{price_server.port}",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }


def test_a_second_update_compares_with_the_team_file(
    price_server: PriceServer, capsys: pytest.CaptureFixture[str]
) -> None:
    old = '[openai.models."old"]\ninput = 3\noutput = 4\n'
    new = '[openai.models."new"]\ninput = 1\noutput = 2\n'
    price_server.reply = [OK, (PRICES + old).encode()]
    assert cli.main(UPDATE) == 0
    capsys.readouterr()

    changed = PRICES.replace("2.25", "2.5").replace("12-15", "12-20")
    price_server.reply = [OK, (changed + new).encode()]
    assert cli.main(UPDATE) == 0
    assert capsys.readouterr().out.splitlines() == [
        "compared with scrimmage-runs/prices.toml",
        "openai: as of 2026-12-15, the new file is as of 2026-12-20",
        "  added new: input 1, output 2",
        "  removed old: input 3, output 4",
        "  changed gpt-4.1: input 2.25 to 2.5",
        "wrote scrimmage-runs/prices.toml",
    ]


def test_an_update_replaces_a_team_file_that_cannot_be_read(
    price_server: PriceServer, capsys: pytest.CaptureFixture[str]
) -> None:
    RUNS.mkdir()
    TEAM_FILE.write_text("not a price file")
    assert cli.main(UPDATE) == 0
    assert "compared with the shipped prices.toml" in capsys.readouterr().out
    assert TEAM_FILE.read_text() == PRICES


# Failures. Nothing is written.


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (PRICES.replace("2.25", '"two"'), "gpt-4.1 input: expected dollars per million tokens"),
        (SECTION + GPT_41 + "input = 0\noutput = 0\n", "input: 0 is below 0.001"),
        (SECTION + GPT_41 + "input = 1\noutput = 0\n", "output: 0 is below 0.001"),
        ("x = " + "[" * 5000, "nested too deeply"),
    ],
    ids=["price is text", "free model", "free output", "nested too deeply"],
)
def test_a_file_that_fails_its_checks_exits_2(
    price_server: PriceServer, capsys: pytest.CaptureFixture[str], body: str, message: str
) -> None:
    price_server.reply = [OK, body.encode()]
    assert cli.main(UPDATE) == 2
    error = capsys.readouterr().err
    assert message in error
    assert "nothing was written" in error
    assert not RUNS.exists()
    assert len(price_server.requests) == 1


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (b"NOT HTTP AT ALL\r\n\r\n", "cannot fetch"),
        (b"HTTP/1.1 200 OK\r\nX: " + b"a" * 70_000 + b"\r\n\r\n", "cannot fetch"),
        (b"HTTP/1.1 200 OK\r\nContent-Length: 5000\r\n\r\nabcde", "5 bytes of the 5000"),
        (OK + b"\xff\xfe\xfd", "not UTF-8"),
    ],
    ids=["not http", "oversized header", "short body", "not text"],
)
def test_a_broken_reply_exits_3(
    price_server: PriceServer, capsys: pytest.CaptureFixture[str], reply: bytes, message: str
) -> None:
    price_server.reply = [reply]
    assert cli.main(UPDATE) == 3
    error = capsys.readouterr().err
    assert message in error
    assert "nothing was written" in error
    assert not RUNS.exists()


def test_a_failed_update_keeps_the_team_file(price_server: PriceServer) -> None:
    assert cli.main(UPDATE) == 0
    price_server.reply = [OK, b"[openai]\nas_of = 5"]
    assert cli.main(UPDATE) == 2
    price_server.reply = [b"HTTP/1.1 500 Broken\r\n\r\n"]
    assert cli.main(UPDATE) == 3
    assert TEAM_FILE.read_text() == PRICES


def test_an_unreachable_server_exits_3(
    price_server: PriceServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(prices_update, "URL", "https://127.0.0.1:1/prices.toml")
    assert cli.main(UPDATE) == 3
    assert "nothing was written" in capsys.readouterr().err
    assert not RUNS.exists()


def test_a_server_error_exits_3_and_a_certificate_we_do_not_trust_exits_3(
    price_server: PriceServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    price_server.reply = [b"HTTP/1.1 500 Broken\r\n\r\n" + PRICES.encode()]
    assert cli.main(UPDATE) == 3
    assert "prices.toml: Broken; nothing was written" in capsys.readouterr().err

    price_server.reply = [OK, PRICES.encode()]
    monkeypatch.setattr(prices_update, "CAFILE", None)  # trust only the system's authorities
    assert cli.main(UPDATE) == 3
    assert "certificate verify failed" in capsys.readouterr().err
    assert len(price_server.requests) == 1  # only the one before the certificate changed
    assert not RUNS.exists()


@pytest.mark.parametrize("url", ["http://127.0.0.1:1/prices.toml", "file:///prices.toml"])
def test_only_an_https_address_is_fetched(
    price_server: PriceServer,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    url: str,
) -> None:
    monkeypatch.setattr(prices_update, "URL", url)
    assert cli.main(UPDATE) == 3
    assert "not an https address" in capsys.readouterr().err


@pytest.mark.parametrize("other_place", ["https://localhost", "http://127.0.0.1"])
def test_a_redirect_is_refused_before_a_request_goes_to_the_other_place(
    price_server: PriceServer, capsys: pytest.CaptureFixture[str], other_place: str
) -> None:
    """Another host is refused, and so is plain HTTP on the same host."""
    location = f"{other_place}:{price_server.port}/prices.toml"
    price_server.reply = [f"HTTP/1.1 302 Found\r\nLocation: {location}\r\n\r\n".encode()]
    assert cli.main(UPDATE) == 3
    assert f"send the request on to {location}, so it was refused" in capsys.readouterr().err
    assert len(price_server.requests) == 1
    assert not RUNS.exists()


def test_a_file_of_exactly_1_mb_is_read_and_one_byte_more_is_refused(
    price_server: PriceServer, capsys: pytest.CaptureFixture[str]
) -> None:
    largest = PRICES.encode().ljust(1_000_000, b"\n")
    price_server.reply = [b"HTTP/1.1 200 OK\r\nContent-Length: 1000000\r\n\r\n", largest]
    assert cli.main(UPDATE) == 0
    assert TEAM_FILE.read_bytes() == largest

    price_server.reply = [OK, largest + b"\n"]
    assert cli.main(UPDATE) == 3
    assert "larger than 1000000 bytes; nothing was written" in capsys.readouterr().err
    assert TEAM_FILE.read_bytes() == largest


@pytest.mark.parametrize(
    "reply",
    [[OK] + [b"#"] * 60, [b"HTTP/1.1 200 OK\r\n"] + [b"X: y\r\n"] * 60],
    ids=["slow body", "slow headers"],
)
def test_the_deadline_covers_the_whole_fetch_not_each_read(
    price_server: PriceServer,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reply: list[bytes],
) -> None:
    """Each part comes quickly, but the whole reply takes 12 seconds."""
    monkeypatch.setattr(prices_update, "TIMEOUT_S", 1.0)
    price_server.reply, price_server.pause = reply, 0.2
    start = time.monotonic()
    assert cli.main(UPDATE) == 3
    assert time.monotonic() - start < 4
    assert "took longer than 1 seconds; nothing was written" in capsys.readouterr().err
    assert not RUNS.exists()


def test_the_deadline_covers_the_name_lookup(
    price_server: PriceServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lookup = socket.getaddrinfo

    def slow_lookup(*args: Any, **kwargs: Any) -> Any:
        time.sleep(1.2)
        return lookup(*args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", slow_lookup)
    monkeypatch.setattr(prices_update, "TIMEOUT_S", 0.5)
    assert cli.main(UPDATE) == 3
    assert "took longer than 0.5 seconds; nothing was written" in capsys.readouterr().err
    assert price_server.requests == []
    assert not RUNS.exists()


def test_the_fetch_goes_through_the_proxy_the_environment_names(
    price_server: PriceServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The privacy page says the request goes to the proxy, not straight to GitHub."""
    for name in ("https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(prices_update, "TIMEOUT_S", 0.5)  # the proxy never answers
    with socket.create_server(("127.0.0.1", 0)) as proxy:
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.getsockname()[1]}")
        assert cli.main(UPDATE) == 3
        proxy.settimeout(5)
        connection, _ = proxy.accept()
        with connection:
            request = connection.recv(200)
    assert request.startswith(f"CONNECT 127.0.0.1:{price_server.port} ".encode())
    assert price_server.requests == []
