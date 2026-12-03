"""A plan secret sent in a URL path is not recorded in any spelling of it.

The agent here sends the secret through httpx as written, in upper and lower case, with every
byte percent-encoded in upper and lower hex, with only its first character encoded, and
quoted whole. The run is a real `scrimmage test` process against a fake server. Every file it
wrote, its stdout and its stderr are then read in any case and after one and two rounds of
percent-decoding.
"""

import http.server
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote

import pytest

from scrimmage import redact

SCRIMMAGE = str(Path(sys.executable).parent / "scrimmage")
SECRET = "Tk9-Path_Secret.Zq7x"

AGENT = """
import os
from urllib.parse import quote
import httpx

PORT = int(os.environ["PROBE_PORT"])


def spellings(s):
    full = "".join(f"%{b:02X}" for b in s.encode())
    return {
        "written": s,
        "upper": s.upper(),
        "lower": s.lower(),
        "every_byte_upper_hex": full,
        "every_byte_lower_hex": full.lower(),
        "first_char_only": f"%{ord(s[0]):02X}" + s[1:],
        "quoted": quote(s, safe=""),
    }


def probe(question):
    secret = question.split(" ", 1)[1]
    codes = []
    for name, spelling in spellings(secret).items():
        reply = httpx.get(f"http://127.0.0.1:{PORT}/v/{name}/{spelling}?q={spelling}")
        codes.append(reply.status_code)
    return "done " + " ".join(map(str, codes))
"""

CONFIG = """[agent]
function = "agent:probe"
runs = 1
max_cost_usd = "none"

[[test]]
name = "path"
question = "httpx ${PROBE_SECRET}"
expect = ["done"]
"""


class Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def fake_server() -> Iterator[int]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.design("service.scrub_path_forms")
@pytest.mark.slow
def test_a_secret_in_a_url_path_is_not_recorded_in_any_spelling(
    tmp_path: Path, fake_server: int
) -> None:
    (tmp_path / "agent.py").write_text(AGENT)
    (tmp_path / "scrimmage.toml").write_text(CONFIG)
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCRIMMAGE_")}
    env |= {"PROBE_SECRET": SECRET, "PROBE_PORT": str(fake_server)}
    done = subprocess.run(
        [SCRIMMAGE, "test", "scrimmage.toml"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    written = [p for p in (tmp_path / "scrimmage-runs").rglob("*") if p.is_file()]
    assert any(p.suffix == ".jsonl" for p in written)
    texts = {str(p): p.read_bytes().decode("utf-8", "replace") for p in written}
    texts |= {"stdout": done.stdout, "stderr": done.stderr}
    for where, text in texts.items():
        once = unquote(text)
        for rounds in (text, once, unquote(once)):
            assert SECRET.lower() not in rounds.lower(), where


@pytest.mark.design("service.scrub_path_forms")
def test_the_span_that_spells_a_value_is_cut_out_and_its_neighbours_stay() -> None:
    value = "Tk9-Path_Secret.Zq7x"
    for spelling in (
        value.upper(),
        value.lower(),
        "".join(f"%{b:02x}" for b in value.encode()),
        f"%{ord(value[0]):02X}{value[1:]}",
        "".join(f"%25{b:02X}" for b in value.encode()),  # percent-encoded twice
    ):
        got = redact.redact(f"GET /v/{spelling}/next?x=1", scrub=(value,))
        assert got == f"GET /v/{redact.REMOVED}/next?x=1", spelling


@pytest.mark.design("service.scrub_path_forms")
def test_a_value_with_non_ascii_characters_is_found_percent_encoded_in_any_case() -> None:
    value = "café-Secret-über"
    assert (
        redact.redact("a/caf%C3%A9-secret-%C3%9CBER/b", scrub=(value,)) == f"a/{redact.REMOVED}/b"
    )
    assert redact.redact("a/CAFÉ-SECRET-ÜBER/b", scrub=(value,)) == f"a/{redact.REMOVED}/b"


@pytest.mark.design("service.scrub_path_forms")
def test_a_short_value_and_a_near_miss_are_left_alone() -> None:
    assert redact.redact("/v/ABCDEFG/%41%42%43", scrub=("abcdefg",)) == "/v/ABCDEFG/%41%42%43"
    text = "/v/tk9-path_secret.zq7/%zz"
    assert redact.redact(text, scrub=("Tk9-Path_Secret.Zq7x",)) == text
