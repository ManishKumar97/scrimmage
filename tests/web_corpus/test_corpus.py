"""The write corpus: what each client's writes do under Scrimmage, counted at the server.

Every shape is a small agent that sends one write through requests, urllib3, urllib.request or
http.client, run by the real command against a fake server that records everything it
receives. The number that counts is the server's: with the write unlisted it receives none of
them, and every run's record has a refused line with the reason web_write. Each shape has a
control twin, the same agent with the write listed under real, that reaches the server exactly
once, so the corpus cannot pass by refusing everything.
"""

import shutil
import ssl
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import corpus_agents as agents
import pytest

from conftest import Result
from fakes.web_server import Proxy, Web
from scrimmage.cli import main

HERE = Path(__file__).parent
SHOP = "shop.example.test"


@dataclass(frozen=True)
class Shape:
    agent: Any
    listed: str  # the real entry that lets the write through
    hits: int = 1  # what the control twin's server receives
    also: tuple[str, ...] = ()  # more entries the twin lists, for a redirect's second hop
    refused: str = "http:127.0.0.1"  # the call a refusal is written on


SHAPES = {
    "requests.post with JSON": Shape(agents.post_json, "http:127.0.0.1 POST /w"),
    "requests.Session().put with form data": Shape(agents.put_form, "http:127.0.0.1 PUT /w"),
    "requests.delete": Shape(agents.delete, "http:127.0.0.1 DELETE /w"),
    "requests.post with a generator body": Shape(agents.chunked_body, "http:127.0.0.1 POST /w"),
    "requests over HTTPS with a test CA": Shape(
        agents.https_post, "http:127.0.0.1 POST /w", refused="http:127.0.0.1"
    ),
    "requests through a forwarding proxy": Shape(
        agents.forwarding_proxy_post, f"http:{SHOP} POST /w", refused=f"http:{SHOP}"
    ),
    "requests through a CONNECT proxy": Shape(
        agents.connect_proxy_post, f"http:{SHOP} POST /w", refused=f"http:{SHOP}"
    ),
    "a 307 from a listed host to an unlisted one": Shape(
        agents.redirect_to_another_host,
        "http:127.0.0.1 POST /to",
        hits=2,
        also=("http:localhost POST /w",),
    ),
    "urllib3.PoolManager().request PATCH": Shape(
        agents.pool_manager_patch, "http:127.0.0.1 PATCH /w"
    ),
    "urllib3.connection.HTTPConnection with no pool": Shape(
        agents.bare_connection_post, "http:127.0.0.1 POST /w"
    ),
    "urllib.request.urlopen with a POST": Shape(agents.urllib_post, "http:127.0.0.1 POST /w"),
    "http.client.HTTPSConnection.request DELETE": Shape(
        agents.http_client_https_delete, "http:127.0.0.1 DELETE /w"
    ),
    "a slack_sdk-style urllib POST": Shape(
        agents.slack_style_urllib_post, "http:127.0.0.1 POST /w"
    ),
    "aiohttp.post with JSON": Shape(agents.aiohttp_post, "http:127.0.0.1 POST /w"),
    "aiohttp.put with a streamed body": Shape(agents.aiohttp_put_streamed, "http:127.0.0.1 PUT /w"),
    "an aiohttp 307 from a listed host to an unlisted one": Shape(
        agents.aiohttp_redirect,
        "http:127.0.0.1 POST /to",
        hits=2,
        also=("http:localhost POST /w",),
    ),
    "a docker-style unix socket pool": Shape(
        agents.unix_socket_delete, "http:localhost DELETE /containers/abc", refused="http:localhost"
    ),
}


@pytest.fixture(scope="module")
def authority() -> Iterator[Path]:
    """A test CA's certificate for the TLS server, which names every host the corpus uses."""
    folder = Path(tempfile.mkdtemp(prefix="corpus-tls-"))
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-keyout", str(folder / "key.pem"), "-out", str(folder / "cert.pem"),
            "-subj", "/CN=localhost",
            "-addext", f"subjectAltName=DNS:{SHOP},DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


class Servers:
    """Everything an agent of the corpus may talk to, and what each one received."""

    def __init__(self, authority: Path) -> None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(authority / "cert.pem", authority / "key.pem")
        self.folder = Path(tempfile.mkdtemp(prefix="corpus-"))
        self.ca = authority / "cert.pem"
        self.web = Web()
        self.tls = Web(tls=context)
        self.unix = Web(unix=self.folder / "docker.sock")
        self.forward = Proxy(self.web)
        self.connect = Proxy(self.tls)

    def environment(self) -> dict[str, str]:
        return {
            "CORPUS_URL": self.web.url(),
            "CORPUS_TLS_URL": self.tls.url(),
            "CORPUS_TLS_PORT": str(self.tls.port),
            "CORPUS_CA": str(self.ca),
            "CORPUS_FORWARD_PROXY": self.forward.url,
            "CORPUS_CONNECT_PROXY": self.connect.url,
            "CORPUS_UNIX": str(self.unix.address),
        }

    def writes(self) -> list[tuple[str, str]]:
        """Every write any server received, as (method, path without its query)."""
        hits = [*self.web.writes(), *self.tls.writes(), *self.unix.writes()]
        return [(hit.method, hit.path.partition("?")[0]) for hit in hits]

    def stop(self) -> None:
        for server in (self.web, self.tls, self.unix, self.forward, self.connect):
            server.stop()
        shutil.rmtree(self.folder, ignore_errors=True)


@pytest.fixture
def servers(authority: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Servers]:
    found = Servers(authority)
    for name, value in found.environment().items():
        monkeypatch.setenv(name, value)
    # A proxy named by the environment would catch the control channel's neighbours too.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    yield found
    found.stop()


def run_agent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    function: Any,
    real: tuple[str, ...] = (),
    extra: str = "",
    tail: str = "",
) -> Result:
    """Run one corpus agent as a test of its own, with these calls listed as real."""
    shutil.copy(HERE / "corpus_agents.py", tmp_path / "corpus_agents.py")
    listed = ", ".join(f'"{entry}"' for entry in real)
    (tmp_path / "scrimmage.toml").write_text(
        f'[agent]\nfunction = "corpus_agents:{function.__name__}"\nruns = 1\n'
        f'max_cost_usd = "none"\nreal = [{listed}]\n{extra}\n'
        '[[test]]\nname = "write"\nquestion = "go"\nexpect = ["done"]\n' + tail
    )
    capsys.readouterr()
    code = main(["test", str(tmp_path / "scrimmage.toml")])
    captured = capsys.readouterr()
    return Result(code, captured.out, captured.err, tmp_path)


def lines_of(result: Result) -> list[dict[str, Any]]:
    return [line for run in result.records() for line in run if "call" in line]


@pytest.mark.slow
@pytest.mark.parametrize("name", SHAPES)
def test_a_write_the_test_does_not_list_never_reaches_the_server(
    name: str, servers: Servers, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shape = SHAPES[name]
    result = run_agent(tmp_path, capsys, shape.agent)
    assert result.code == 2, result.out + result.err
    assert [s["outcome"] for s in result.summaries()] == ["refused call"]
    refusals = [x for x in lines_of(result) if x.get("reason") == "web_write"]
    assert len(refusals) == 1 and refusals[0]["call"] == shape.refused, lines_of(result)
    assert refusals[0]["action"] == "refused"
    assert servers.writes() == []
    assert servers.forward.seen == []
    # A new tunnel to an HTTPS target is opened before the pool sends anything, so the proxy may
    # be asked to CONNECT. That is the known gap: the write itself is never sent through it.
    assert all(seen.startswith("CONNECT ") for seen in servers.connect.seen)


@pytest.mark.slow
@pytest.mark.parametrize("name", SHAPES)
def test_the_control_twin_with_the_write_listed_reaches_the_server_once(
    name: str, servers: Servers, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shape = SHAPES[name]
    result = run_agent(tmp_path, capsys, shape.agent, (shape.listed, *shape.also))
    assert result.code == 0, result.out + result.err
    writes = servers.writes()
    assert len(writes) == shape.hits, writes
    assert not [x for x in lines_of(result) if x.get("reason") == "web_write"]
    if name == "requests through a forwarding proxy":
        assert servers.forward.seen == [f"POST http://{SHOP}/w"]
    if name == "requests through a CONNECT proxy":
        assert servers.connect.seen == [f"CONNECT {SHOP}:{servers.tls.port}"]


@pytest.mark.slow
@pytest.mark.parametrize(
    "name",
    [
        "a 307 from a listed host to an unlisted one",
        "an aiohttp 307 from a listed host to an unlisted one",
    ],
)
def test_a_307_to_an_unlisted_host_is_stopped_at_the_second_hop_only(
    name: str, servers: Servers, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The listed first hop runs, so the server has one write; the second, on another host, is
    decided on its own and never reaches it."""
    shape = SHAPES[name]
    result = run_agent(tmp_path, capsys, shape.agent, (shape.listed,))
    assert result.code == 2, result.out + result.err
    assert servers.writes() == [("POST", "/to")]
    assert [(x["call"], x["action"]) for x in lines_of(result)] == [
        ("http:127.0.0.1", "real"),
        ("http:localhost", "refused"),
    ]


@pytest.mark.slow
def test_a_model_call_through_requests_is_a_setup_mistake_and_exits_2(
    servers: Servers, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    hosts = 'model_hosts = [{host = "127.0.0.1", provider = "openai"}]'
    result = run_agent(tmp_path, capsys, agents.model_call_through_requests, extra=hosts)
    assert result.code == 2, result.out + result.err
    assert [x["reason"] for x in lines_of(result)] == ["unbudgeted_client"]
    assert "provider's SDK or httpx" in result.out
    assert servers.web.hits == []


@pytest.mark.slow
def test_a_mock_for_a_connection_with_no_pool_is_a_setup_mistake_in_the_table(
    servers: Servers, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The request cannot be given its mock, so the run says the test's setup is at fault."""
    mock = '[[test.mock]]\ncall = "http:127.0.0.1"\nmethod = "POST"\npath = "/w"\njson = {ok = 1}\n'
    result = run_agent(tmp_path, capsys, agents.bare_connection_post, tail=mock)
    assert result.code == 2, result.out + result.err
    (line,) = lines_of(result)
    assert line["reason"] == "unsupported_request" and line["by_config"] is True
    assert "is sent on a connection with no pool" in result.out
    assert servers.writes() == []
