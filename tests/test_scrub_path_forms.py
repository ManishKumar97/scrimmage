"""A plan secret sent in a URL path is not recorded in any spelling of it.

The agent here sends the secret through httpx as written, in upper and lower case, with every
byte percent-encoded in upper and lower hex, with only its first character encoded, and
quoted whole. The run is a real `scrimmage test` process against a fake server. Every file it
wrote, its stdout and its stderr are then read in any case and after one and two rounds of
percent-decoding.
"""

import errno
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote

import pytest

from scrimmage import records, redact

SCRIMMAGE = str(Path(sys.executable).parent / "scrimmage")
SECRET = "Tk9-Path_Secret.Zq7x"
STRASSE = "Straße-Path_Secret.Zq7x"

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
@pytest.mark.parametrize("secret", [SECRET, STRASSE])
def test_a_secret_in_a_url_path_is_not_recorded_in_a_percent_escaped_or_cased_spelling(
    tmp_path: Path, fake_server: int, secret: str
) -> None:
    (tmp_path / "agent.py").write_text(AGENT)
    (tmp_path / "scrimmage.toml").write_text(CONFIG)
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCRIMMAGE_")}
    env |= {"PROBE_SECRET": secret, "PROBE_PORT": str(fake_server)}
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
            assert secret.casefold() not in rounds.casefold(), where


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


CASE_CLASSES = {
    "sharp s": ("Stra\u00dfe-secret-key", "STRASSE-SECRET-KEY"),
    "sharp s, the other way": ("STRASSE-secret-key", "stra\u00dfe-secret-key"),
    "ligature": ("\ufb01nal-secret-key", "FINAL-SECRET-KEY"),
    "dotless i": ("\u0131s\u0131-secret-key", "ISI-SECRET-KEY"),
    "dotted capital i": ("\u0130stanbul-secret", "\u0130STANBUL-SECRET"),
    "long s": ("\u017fecret-value-1", "SECRET-VALUE-1"),
    "final sigma": (
        "\u03bf\u03b4\u03c5\u03c3\u03c3\u03b5\u03cd\u03c2-key",
        "\u039f\u0394\u03a5\u03a3\u03a3\u0395\u038e\u03a3-KEY",
    ),
}


@pytest.mark.design("service.scrub_path_forms")
@pytest.mark.parametrize("name", CASE_CLASSES)
def test_a_value_is_removed_where_only_its_case_folding_matches(name: str) -> None:
    value, spelled = CASE_CLASSES[name]
    assert redact.redact(f"/v/{spelled}/x", scrub=(value,)) == f"/v/{redact.REMOVED}/x"


@pytest.mark.design("service.scrub_path_forms")
def test_a_value_is_removed_from_a_json_blob_in_any_case_with_escaped_characters() -> None:
    value = "caf\u00e9-Secret-\u00fcber"
    blob = json.dumps({"k": "CAF\u00c9-SECRET-\u00dcBER", "n": "cAf\u00c9-secret-\u00fcBer"})
    assert "\\u00c9" in blob
    got = redact.redact(blob, scrub=(value,))
    assert json.loads(got) == {"k": redact.REMOVED, "n": redact.REMOVED}


@pytest.mark.design("service.scrub_path_forms")
def test_many_hits_in_one_text_take_linear_time() -> None:
    value = "Tk9-Path_Secret.Zq7x"

    def took(hits: int) -> float:
        text = ("x " + value.upper() + " ") * hits
        start = time.perf_counter()
        cleaned, count = redact.remove_values(text, (value,))
        spent = time.perf_counter() - start
        assert count == hits and cleaned == ("x " + redact.REMOVED + " ") * hits
        return spent

    took(1000)
    tenth = min(took(10_000) for _ in range(5))
    whole = min(took(100_000) for _ in range(5))
    assert whole < 5.0, whole
    assert whole < 30 * tenth, (tenth, whole)  # linear is 10 times, a per-hit rebuild 100


@pytest.mark.design("service.scrub_path_forms")
def test_a_text_of_escapes_is_read_in_bounded_memory() -> None:
    text = "%41" * 1_000_000  # 3 MB
    tracemalloc.start()
    try:
        redact.remove_values(text, ("Tk9-Path_Secret.Zq7x",))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 12 * len(text), peak


@pytest.mark.design("service.scrub_path_forms")
def test_a_text_without_escapes_builds_no_offset_arrays() -> None:
    text = "plain text " * 300_000
    tracemalloc.start()
    try:
        redact.remove_values(text, ("Tk9-Path_Secret.Zq7x",))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4 * len(text), peak


def peak_of(text: str) -> int:
    tracemalloc.start()
    try:
        redact.remove_values(text, ("Tk9-Path_Secret.Zq7x",))
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.design("service.scrub_path_forms")
def test_one_expanding_character_in_a_large_text_builds_no_map_of_the_text() -> None:
    text = "plain text " * 300_000 + "\u00df TK9-PATH_SECRET.ZQ7X"
    assert peak_of(text) < 16 * len(text)  # casefold itself needs about 13 bytes a character


@pytest.mark.design("service.scrub_path_forms")
def test_a_text_of_escaped_expanding_characters_is_read_in_bounded_memory() -> None:
    text = "%C3%9F" * 200_000  # 1.2 MB of the escape of one sharp s each
    assert peak_of(text) < 24 * len(text)


@pytest.mark.design("service.scrub_path_forms")
def test_a_match_after_expanding_characters_is_cut_at_the_right_place() -> None:
    value = "Tk9-Path_Secret.Zq7x"
    text = "\u00df\ufb01 \u00dfx " + value.upper() + " \u00df\u00df end"
    got = redact.redact(text, scrub=(value,))
    assert got == "\u00df\ufb01 \u00dfx " + redact.REMOVED + " \u00df\u00df end"
    # Where the value is inside a run of escapes that hold expanding characters.
    escaped = "%C3%9F%EF%AC%81-" + "".join(f"%{b:02x}" for b in value.upper().encode()) + "-%C3%9F"
    assert redact.redact(escaped, scrub=(value,)) == "%C3%9F%EF%AC%81-" + redact.REMOVED + "-%C3%9F"


@pytest.mark.design("service.scrub_path_forms")
def test_every_character_that_casefolds_to_more_than_one_is_in_the_search() -> None:
    every = [chr(c) for c in range(0x110000) if len(chr(c).casefold()) > 1]
    pattern = redact.expanding()
    assert all(pattern.fullmatch(c) for c in every)


SECRET_TEXT = "before qv-0123456789abcdef after\n"
VALUE = "qv-0123456789abcdef"


def store_with(tmp_path: Path) -> tuple["records.RecordStore", Path, Path]:
    store = records.RecordStore(tmp_path / "records")
    store.scrub = (VALUE,)
    log, out = tmp_path / "records" / "run.log", tmp_path / "records" / "run.out"
    log.write_text(SECRET_TEXT)
    out.write_text(SECRET_TEXT)
    return store, log, out


@pytest.mark.design("service.scrub_path_forms")
def test_a_file_that_cannot_be_read_is_replaced_by_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, log, _ = store_with(tmp_path)

    def fails(text: str, scrub: object) -> tuple[str, int]:
        raise MemoryError

    monkeypatch.setattr(records, "remove_values", fails)
    store.scrub_file(log)
    assert VALUE not in log.read_text() and redact.REMOVED in log.read_text()
    err = capsys.readouterr().err
    assert "run.log" in err and "MemoryError" in err
    original = Path.read_bytes

    def no_room_to_read(self: Path) -> bytes:
        raise MemoryError

    monkeypatch.setattr(Path, "read_bytes", no_room_to_read)
    log.write_text(SECRET_TEXT)
    store.scrub_file(log)
    monkeypatch.setattr(Path, "read_bytes", original)
    assert VALUE not in log.read_text()


@pytest.mark.design("service.scrub_path_forms")
@pytest.mark.parametrize("during", ["scrub", "write"])
def test_a_stop_mid_scrub_deletes_the_file_and_still_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    store, log, _ = store_with(tmp_path)

    def stopped(*args: object) -> tuple[str, int]:
        raise KeyboardInterrupt

    if during == "scrub":
        monkeypatch.setattr(records, "remove_values", stopped)
    else:
        monkeypatch.setattr(store, "replace_file", stopped)
    with pytest.raises(KeyboardInterrupt):
        store.scrub_file(log)
    assert not log.exists()


@pytest.mark.design("service.scrub_path_forms")
def test_a_file_that_cannot_be_rewritten_is_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, log, _ = store_with(tmp_path)

    def full(path: Path, text: str) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(store, "replace_file", full)
    store.scrub_file(log)
    assert not log.exists()
    assert "run.log" in capsys.readouterr().err
    assert sorted(p.name for p in log.parent.iterdir()) == ["run.out"]  # no temporary left


@pytest.mark.design("service.scrub_path_forms")
def test_a_failed_scrub_of_the_log_still_scrubs_the_out_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, log, out = store_with(tmp_path)
    real = redact.remove_values

    def fails_once(text: str, scrub: object) -> tuple[str, int]:
        if not getattr(fails_once, "done", False):
            fails_once.done = True  # type: ignore[attr-defined]
            raise MemoryError
        return real(text, scrub)  # type: ignore[arg-type]

    monkeypatch.setattr(records, "remove_values", fails_once)
    for written in ("log", "out"):  # as the runner does
        store.scrub_file(tmp_path / "records" / f"run.{written}")
    assert VALUE not in log.read_text() and VALUE not in out.read_text()
    assert out.read_text() == "before " + redact.REMOVED + " after\n"


@pytest.mark.design("service.scrub_path_forms")
def test_a_capital_u_json_escape_is_read_like_a_small_one() -> None:
    value = "caf\u00e9-Secret-\u00fcber"
    got = redact.redact("x CAF\\U00c9-SECRET-\\U00dcBER y", scrub=(value,))
    assert got == f"x {redact.REMOVED} y"
