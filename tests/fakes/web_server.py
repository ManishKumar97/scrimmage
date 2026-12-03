"""A fake web server that counts what it receives, and the proxies and sockets around it.

A gate test is judged by what reaches the server, not by what the client says it sent. So the
server records every request it is given, whatever its method, and the tests assert on that
list: a refused write leaves it empty, a listed write leaves one entry.
"""

import contextlib
import gzip
import socket
import socketserver
import ssl
import struct
import threading
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlsplit

from ports import free_port

BIG = 11 * 1024 * 1024  # a body over the 10 MB a change reads


class Hit(NamedTuple):
    method: str
    path: str
    body: bytes
    headers: dict[str, str]


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # a client that hung up, as a reset test makes it, is not a failure of the server


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass


def body_of(handler: BaseHTTPRequestHandler) -> bytes:
    """The request body, whether it came with a length or in chunks."""
    if handler.headers.get("Transfer-Encoding", "").lower() == "chunked":
        data = b""
        while True:
            size = int(handler.rfile.readline().split(b";")[0].strip() or b"0", 16)
            if size == 0:
                handler.rfile.readline()
                return data
            data += handler.rfile.read(size)
            handler.rfile.readline()
    return handler.rfile.read(int(handler.headers.get("Content-Length") or 0))


class Web:
    """A real server that answers every method and counts each request it gets.

    Paths with a meaning: /to?to=URL answers 307 and /see?to=URL answers 303, both to URL;
    /reset closes the connection with a reset; /stall holds the reply until release is set;
    /big answers a body over 10 MB; /text, /gz and /chunked answer text, gzip and chunks; every
    other path answers 200 with a small JSON body.
    """

    def __init__(self, tls: ssl.SSLContext | None = None, unix: Path | None = None) -> None:
        web = self
        self.hits: list[Hit] = []
        self.release = threading.Event()
        self.scheme = "http" if tls is None else "https"

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self) -> None:
                body = body_of(self)
                web.hits.append(Hit(self.command, self.path, body, dict(self.headers.items())))
                split = urlsplit(self.path)
                where = parse_qs(split.query).get("to", [""])[0]
                if split.path == "/reset":
                    self.connection.setsockopt(
                        socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                    )
                    self.connection.close()
                    self.close_connection = True
                    return
                if split.path == "/stall":
                    web.release.wait(30)
                    return
                if split.path in ("/to", "/see"):
                    self.send_response(307 if split.path == "/to" else 303)
                    self.send_header("Location", where)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if split.path == "/chunked":  # five pieces and no length
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for piece in (b"one ", b"two ", b"three ", b"four ", b"five"):
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                    self.wfile.write(b"0\r\n\r\n")
                    return
                kind, reply = "application/json", b'{"ok": true}'
                if split.path == "/big":
                    kind, reply = "text/plain", b"x" * BIG
                if split.path == "/text":
                    kind, reply = "text/plain; charset=utf-8", b"SKU-42: 12 in stock"
                if split.path == "/gz":
                    kind, reply = "text/plain", gzip.compress(b"SKU-42: 12 in stock")
                self.send_response(200)
                self.send_header("Content-Type", kind)
                if split.path == "/gz":
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(reply)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = answer

            def log_message(self, format: str, *args: object) -> None:
                del format, args

            def address_string(self) -> str:
                return "unix"

        self.server: socketserver.BaseServer
        if unix is not None:
            self.server = UnixServer(str(unix), Handler)
            self.address: Any = str(unix)
        else:
            self.server = QuietServer(("127.0.0.1", 0), Handler)
            if tls is not None:
                self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
            self.address = self.server.server_address
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return int(self.address[1])

    def url(self, path: str = "/", host: str = "127.0.0.1") -> str:
        return f"{self.scheme}://{host}:{self.port}{path}"

    def writes(self) -> list[Hit]:
        """What reached the server that is not a read."""
        return [hit for hit in self.hits if hit.method not in ("GET", "HEAD")]

    def stop(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class Proxy:
    """A proxy in front of one fake server: a forwarding HTTP proxy, and a CONNECT tunnel.

    Every name it is asked for is sent to the one upstream, so a test can use a made-up host
    for the target and still reach the fake server. seen lists what the proxy was given, as
    "METHOD target": a request refused at the gate never reaches it.
    """

    def __init__(self, upstream: Web) -> None:
        proxy = self
        self.seen: list[str] = []
        self.upstream = upstream

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def forward(self) -> None:
                body = body_of(self)
                proxy.seen.append(f"{self.command} {self.path}")
                path = urlsplit(self.path)
                target = path.path + (f"?{path.query}" if path.query else "")
                conn = HTTPConnection("127.0.0.1", upstream.port, timeout=10)
                conn.request(self.command, target, body or None)
                got = conn.getresponse()
                data = got.read()
                self.send_response(got.status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
                conn.close()

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = forward

            def do_CONNECT(self) -> None:
                proxy.seen.append(f"CONNECT {self.path}")
                far = socket.create_connection(("127.0.0.1", upstream.port), timeout=10)
                self.send_response(200, "Connection established")
                self.end_headers()
                self.connection.setblocking(True)
                pipe(self.connection, far)
                self.close_connection = True

            def log_message(self, format: str, *args: object) -> None:
                del format, args

        self.server = QuietServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


def pipe(near: socket.socket, far: socket.socket) -> None:
    """Copy bytes both ways until either side closes."""

    def copy(source: socket.socket, sink: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                sink.sendall(data)
        except OSError:
            pass
        finally:
            for s in (source, sink):
                with contextlib.suppress(OSError):
                    s.shutdown(socket.SHUT_RDWR)

    thread = threading.Thread(target=copy, args=(far, near), daemon=True)
    thread.start()
    copy(near, far)
    thread.join(5)
    far.close()


def closed_port() -> int:
    """A port on this machine that nothing listens on, claimed so no test server takes it."""
    return free_port()
