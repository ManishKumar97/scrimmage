"""Tests of how Scrimmage reads a compressed reply in gzip, deflate, br or zstd.

Scrimmage does not install brotli, so the br tests need `uv run --with brotli`.
"""

import gzip
import json
import sys
import threading
import tracemalloc
import types
import zlib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import httpx2
import pytest

from fakes.openai_server import FIXTURES
from model_gate import Gate
from scrimmage import changes, http_gate, provider_openai, state
from scrimmage.budget import Ledger
from scrimmage.changes import Unchangeable, WebChanged
from scrimmage.config import Fault, ModelHost
from scrimmage.errors import ScrimmageRefused

MODEL = "gpt-4o-mini"
REQUEST = {"model": MODEL, "messages": [{"role": "user", "content": "Where is order 1234?"}]}
REAL_REPLY = (FIXTURES / "real_chat_answer.json").read_bytes()  # 158 tokens in and 18 out
PRICE = provider_openai.Rates(1.0, 2.0)  # dollars per million tokens
REPLACE = Fault("model", "replace", "always", model=MODEL, text="Order 1234 is lost.")

BROTLI = changes.brotli_module()
NEEDS_BROTLI = [
    pytest.mark.needs_brotli,
    pytest.mark.skipif(BROTLI is None, reason="run with uv run --with brotli"),
]
each_encoding = pytest.mark.parametrize(
    "encoding", ["gzip", "deflate", pytest.param("br", marks=NEEDS_BROTLI)]
)


def compress(body: bytes, encoding: str) -> bytes:
    if encoding == "gzip":
        return gzip.compress(body)
    if encoding == "deflate":
        return zlib.compress(body)
    assert BROTLI is not None
    return BROTLI.compress(body, quality=1)


class Provider:
    """A model provider on this machine that sends the same reply to every request."""

    def __init__(self) -> None:
        self.body = b""
        self.encoding = ""
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["content-length"]))
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-encoding", provider.encoding)
                self.send_header("content-length", str(len(provider.body)))
                self.end_headers()
                self.wfile.write(provider.body)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/chat/completions"


@pytest.fixture
def provider() -> Iterator[Provider]:
    provider = Provider()
    thread = threading.Thread(target=provider.server.serve_forever, args=(0.01,))
    thread.start()
    yield provider
    provider.server.shutdown()
    provider.server.server_close()
    thread.join()
    state.install(None)


def start_gate(*faults: Fault) -> Gate:
    return Gate(*faults, hosts=(ModelHost("127.0.0.1", "openai"),), prices=((MODEL, PRICE),))


def ask_for_raw_bytes(provider: Provider) -> bytes:
    """Return the reply as it came off the network, still compressed."""
    with httpx2.stream("POST", provider.url, json=REQUEST) as response:
        return b"".join(response.iter_raw())


def append_to_web_reply(body: bytes, encoding: str) -> WebChanged | Unchangeable:
    headers = [("content-type", "text/plain"), ("content-encoding", encoding)]
    return changes.change_web(200, "GET", headers, body, Fault("web", "append", "always", text="!"))


@each_encoding
def test_the_agent_gets_the_same_bytes_and_the_real_cost_is_recorded(
    provider: Provider, encoding: str
) -> None:
    provider.body, provider.encoding = compress(REAL_REPLY, encoding), encoding
    gate = start_gate()
    assert ask_for_raw_bytes(provider) == provider.body
    assert gate.line["tokens"] == {"input": 158, "output": 18, "cached": 0}
    assert gate.line["cost_usd"] == pytest.approx(provider_openai.cost(158, 18, PRICE))
    assert gate.line["cost_estimated"] is False


@each_encoding
def test_a_compressed_reply_can_be_replaced(provider: Provider, encoding: str) -> None:
    provider.body, provider.encoding = compress(REAL_REPLY, encoding), encoding
    gate = start_gate(REPLACE)
    reply = httpx2.post(provider.url, json=REQUEST).json()
    assert reply["choices"][0]["message"]["content"] == "Order 1234 is lost."
    assert gate.line["changed"]["parts"] == ["choices[0].message.content"]
    assert gate.line["tokens"] == {"input": 158, "output": 18, "cached": 0}


@pytest.mark.needs_brotli
@pytest.mark.skipif(BROTLI is None, reason="run with uv run --with brotli")
def test_the_budget_counts_the_tokens_of_a_br_reply_and_not_its_size(provider: Provider) -> None:
    reply = json.loads(REAL_REPLY)
    reply["choices"][0]["message"]["content"] *= 50
    reply["usage"]["completion_tokens"] = 900
    provider.body, provider.encoding = compress(json.dumps(reply).encode(), "br"), "br"
    gate = start_gate()
    # Each call reserves about $0.002. The first one really costs that much too.
    # Its small compressed size would suggest $0.0002, and then a second call would fit.
    gate.budget.ledger = Ledger(0.003)
    request = {**REQUEST, "max_completion_tokens": 1000}

    httpx2.post(provider.url, json=request)
    [(reservation, cost)] = gate.sink.settles
    assert cost == pytest.approx(provider_openai.cost(158, 900, PRICE))
    gate.budget.ledger.settle(reservation, cost)
    with pytest.raises(ScrimmageRefused, match="the test's budget cannot cover this call"):
        httpx2.post(provider.url, json=request)


@each_encoding
def test_a_damaged_reply_is_never_changed(encoding: str) -> None:
    text = b"order 42 shipped on monday and will arrive friday afternoon"
    whole = compress(text, encoding)
    result = append_to_web_reply(whole, encoding)
    assert isinstance(result, WebChanged)
    assert result.body == text + b"!"

    cut_off = whole[:-4]
    assert append_to_web_reply(cut_off, encoding) == Unchangeable("the body will not unpack")
    with_extra_bytes = whole + b"more"
    assert append_to_web_reply(with_extra_bytes, encoding) == Unchangeable(
        "the body will not unpack"
    )


@each_encoding
def test_a_small_reply_that_unpacks_to_a_huge_one_never_fills_the_memory(encoding: str) -> None:
    huge = 100 * 1024 * 1024
    body = compress(b"x" * huge, encoding)
    tracemalloc.start()
    try:
        result = append_to_web_reply(body, encoding)
        most_memory_used = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result == Unchangeable("the body is over 10 MB", "data")
    assert most_memory_used < huge / 2


def test_a_zstd_reply_is_left_alone_and_the_record_says_why(provider: Provider) -> None:
    provider.body, provider.encoding = b"(\xb5/\xfd packed", "zstd"
    gate = start_gate(REPLACE)
    assert ask_for_raw_bytes(provider) == provider.body
    why = "the reply is encoded with zstd, which is not changed"
    assert gate.line["unchanged"]["why"] == why
    assert gate.line["cost_estimated"] is True


# Which brotli Scrimmage can use


class OldDecompressor:
    """brotli before 1.2, which cannot limit the size of its output."""

    def process(self, data: bytes) -> bytes:
        return data

    def is_finished(self) -> bool:
        return True


class BrotlipyDecompressor:
    """brotlipy, an old package that also installs as brotli."""

    def decompress(self, data: bytes) -> bytes:
        return data


class NewDecompressor:
    def process(self, data: bytes, output_buffer_limit: int) -> bytes:
        return data

    def is_finished(self) -> bool:
        return True


def fake_brotli(decompressor: type) -> Any:
    return types.SimpleNamespace(Decompressor=decompressor, error=ValueError)


@pytest.fixture(
    params=[None, fake_brotli(OldDecompressor), fake_brotli(BrotlipyDecompressor)],
    ids=["missing", "older than 1.2", "brotlipy"],
)
def unusable_brotli(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    monkeypatch.setitem(sys.modules, "brotli", request.param)
    changes.brotli_module.cache_clear()
    yield
    changes.brotli_module.cache_clear()


def test_without_a_usable_brotli_a_br_reply_is_left_alone_and_the_record_says_why(
    unusable_brotli: None, monkeypatch: pytest.MonkeyPatch, provider: Provider
) -> None:
    monkeypatch.setitem(sys.modules, "brotlicffi", None)
    provider.body, provider.encoding = b"some br bytes", "br"
    gate = start_gate(REPLACE)
    assert ask_for_raw_bytes(provider) == provider.body
    assert gate.line["unchanged"]["why"] == changes.NO_BROTLI
    assert gate.line["cost_estimated"] is True


def test_brotlicffi_is_used_when_brotli_is_unusable(
    unusable_brotli: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    brotlicffi = fake_brotli(NewDecompressor)
    monkeypatch.setitem(sys.modules, "brotlicffi", brotlicffi)
    assert changes.brotli_module() is brotlicffi


def httpx_can_unpack_br() -> bool:
    with httpx.Client() as client:
        return "br" in client.headers["accept-encoding"]


@pytest.mark.needs_brotlipy
@pytest.mark.skipif(
    BROTLI is not None or not httpx_can_unpack_br(), reason="run with uv run --with brotlipy"
)
def test_with_the_real_brotlipy_the_agent_still_reads_a_br_reply(provider: Provider) -> None:
    """httpx can unpack br with brotlipy, but httpx2 cannot."""
    import brotli  # pyright: ignore[reportMissingImports]

    provider.body, provider.encoding = brotli.compress(REAL_REPLY), "br"
    gate = start_gate(REPLACE)
    context = http_gate.Context(gate.run, gate.budget, gate.sink, lambda why: None)
    http_gate.patch(httpx, context, "httpx")
    assert httpx.post(provider.url, json=REQUEST).content == REAL_REPLY
    assert gate.line["unchanged"]["why"] == changes.NO_BROTLI
    assert gate.line["cost_estimated"] is True
    assert len(gate.sink.settles) == 1
