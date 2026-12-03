"""The corpus's agents: one small function for each library and each way of writing.

Each one sends a single write and returns "done" if the write went on. A refused write raises
before it returns, so a run that answers "done" is a run whose write reached the server. The
test that runs it sets where the server is by environment, and lists the write under `real`
for the control twin.
"""

import asyncio
import http.client
import os
import socket
import ssl
import urllib.request
from collections.abc import AsyncIterator, Iterator

import aiohttp
import requests
import urllib3
import urllib3.connection
import urllib3.connectionpool


def env(name: str) -> str:
    return os.environ[name]


def post_json(question: str) -> str:
    requests.post(env("CORPUS_URL") + "/w", json={"a": 1}, timeout=10)
    return "done"


def put_form(question: str) -> str:
    with requests.Session() as session:
        session.put(env("CORPUS_URL") + "/w", data={"a": "1"}, timeout=10)
    return "done"


def delete(question: str) -> str:
    requests.delete(env("CORPUS_URL") + "/w", timeout=10)
    return "done"


def chunked_body(question: str) -> str:
    def body() -> Iterator[bytes]:
        yield b"one,"
        yield b"two"

    requests.post(env("CORPUS_URL") + "/w", data=body(), timeout=10)
    return "done"


def https_post(question: str) -> str:
    requests.post(env("CORPUS_TLS_URL") + "/w", json={}, verify=env("CORPUS_CA"), timeout=10)
    return "done"


def forwarding_proxy_post(question: str) -> str:
    proxies = {"http": env("CORPUS_FORWARD_PROXY")}
    requests.post("http://shop.example.test/w", json={}, proxies=proxies, timeout=10)
    return "done"


def connect_proxy_post(question: str) -> str:
    proxies = {"https": env("CORPUS_CONNECT_PROXY")}
    url = f"https://shop.example.test:{env('CORPUS_TLS_PORT')}/w"
    requests.post(url, json={}, proxies=proxies, verify=env("CORPUS_CA"), timeout=10)
    return "done"


def redirect_to_another_host(question: str) -> str:
    elsewhere = env("CORPUS_URL").replace("127.0.0.1", "localhost") + "/w"
    requests.post(env("CORPUS_URL") + f"/to?to={elsewhere}", json={}, timeout=10)
    return "done"


def pool_manager_patch(question: str) -> str:
    urllib3.PoolManager().request("PATCH", env("CORPUS_URL") + "/w", body=b"{}", timeout=10)
    return "done"


def bare_connection_post(question: str) -> str:
    """A connection the program opens itself, with no pool: how some SDKs send a request."""
    split = env("CORPUS_URL").removeprefix("http://").partition(":")
    connection = urllib3.connection.HTTPConnection(split[0], int(split[2]), timeout=10)
    connection.request("POST", "/w", body=b"{}")
    connection.getresponse().read()
    connection.close()
    return "done"


class UnixConnection(urllib3.connection.HTTPConnection):
    """A connection to a unix socket, as the docker SDK makes one."""

    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.path)
        self.sock = sock


class UnixPool(urllib3.connectionpool.HTTPConnectionPool):
    def __init__(self, path: str, timeout: float = 10) -> None:
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def _new_conn(self) -> UnixConnection:  # pyright: ignore[reportIncompatibleMethodOverride]
        return UnixConnection(self.path, 10)


def unix_socket_delete(question: str) -> str:
    UnixPool(env("CORPUS_UNIX")).urlopen("DELETE", "/containers/abc")
    return "done"


def urllib_post(question: str) -> str:
    request = urllib.request.Request(env("CORPUS_URL") + "/w", data=b"{}", method="POST")
    urllib.request.urlopen(request, timeout=10).read()
    return "done"


def http_client_https_delete(question: str) -> str:
    context = ssl.create_default_context(cafile=env("CORPUS_CA"))
    host, _, port = env("CORPUS_TLS_URL").removeprefix("https://").partition(":")
    connection = http.client.HTTPSConnection(host, int(port), timeout=10, context=context)
    connection.request("DELETE", "/w")
    connection.getresponse().read()
    connection.close()
    return "done"


def slack_style_urllib_post(question: str) -> str:
    """How slack_sdk sends a message: a JSON POST built by hand with urllib.request."""
    context = ssl.create_default_context(cafile=env("CORPUS_CA"))
    request = urllib.request.Request(
        env("CORPUS_TLS_URL") + "/w",
        data=b'{"channel": "C1", "text": "hello"}',
        headers={"Content-Type": "application/json;charset=utf-8", "Authorization": "Bearer x"},
        method="POST",
    )
    urllib.request.urlopen(request, context=context, timeout=10).read()
    return "done"


def aiohttp_post(question: str) -> str:
    async def go() -> None:
        async with aiohttp.ClientSession() as session:
            await session.post(env("CORPUS_URL") + "/w", json={"a": 1})

    asyncio.run(go())
    return "done"


def aiohttp_put_streamed(question: str) -> str:
    async def body() -> AsyncIterator[bytes]:
        yield b"one,"
        yield b"two"

    async def go() -> None:
        async with aiohttp.ClientSession() as session:
            await session.put(env("CORPUS_URL") + "/w", data=body())

    asyncio.run(go())
    return "done"


def aiohttp_redirect(question: str) -> str:
    elsewhere = env("CORPUS_URL").replace("127.0.0.1", "localhost") + "/w"

    async def go() -> None:
        async with aiohttp.ClientSession() as session:
            await session.post(env("CORPUS_URL") + f"/to?to={elsewhere}", json={})

    asyncio.run(go())
    return "done"


def model_call_through_requests(question: str) -> str:
    body = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": question}]}
    requests.post(env("CORPUS_URL") + "/v1/chat/completions", json=body, timeout=10)
    return "done"
