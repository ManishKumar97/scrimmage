"""A small web server that answers like the OpenAI API, so that no test needs a key or money."""

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

ANSWER = "Order 1234 is shipped."


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    was_busy = False

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["model"] == "hangs-up":
            self.close_connection = True
        elif body["model"] == "busy-once" and not Handler.was_busy:
            Handler.was_busy = True
            self.reply(429, {"error": {"message": "Rate limit reached"}}, {"retry-after-ms": "1"})
        elif body.get("stream"):
            self.reply_in_two_pieces()
        elif self.path.endswith("/chat/completions"):
            message = {"role": "assistant", "content": ANSWER}
            usage = {"prompt_tokens": 12, "completion_tokens": 7}
            self.reply(200, {"choices": [{"message": message}], "usage": usage})
        else:
            text = {"type": "output_text", "text": ANSWER}
            output = [{"type": "message", "content": [text]}]
            usage = {"input_tokens": 12, "output_tokens": 7}
            self.reply(200, {"output": output, "usage": usage})

    def reply_in_two_pieces(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")  # the end of the connection ends the reply
        self.end_headers()
        for piece in (ANSWER[:10], ANSWER[10:]):
            event = {"type": "response.output_text.delta", "delta": piece}
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            time.sleep(0.5)

    def reply(
        self, status: int, body: dict[str, Any], headers: dict[str, str] | None = None
    ) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        headers = {"Content-Type": "application/json", "Content-Length": str(len(data))} | (
            headers or {}
        )
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        pass  # keep the output of the tests short


@contextmanager
def start_fake_model() -> Iterator[str]:
    """Run the server and return its address, as OPENAI_BASE_URL needs it."""
    Handler.was_busy = False
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
