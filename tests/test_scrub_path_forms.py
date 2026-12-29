"""A value from ${NAME} is removed from the records however a URL or JSON writes it."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote, quote_plus, unquote

import pytest

from fakes.web_server import Web
from scrimmage.redact import REMOVED, redact, remove_values

SCRIMMAGE = Path(sys.executable).parent / "scrimmage"
SECRET = 'Tk9-Path/Secret=Zq 7x"é'

AGENT = """
import json
from pathlib import Path

import httpx


def fetch_urls(question):
    for url in json.loads(Path("urls.json").read_text()):
        httpx.get(url)
    return "done"
"""

CONFIG = """
[agent]
function = "agent:fetch_urls"
runs = 1
max_cost_usd = "none"

[[test]]
name = "path"
question = "httpx ${PATH_SECRET}"
expect = ["done"]
"""


def url_spellings(secret: str) -> dict[str, str]:
    """Return the ways a URL can write the secret."""
    every_byte = "".join(f"%{byte:02X}" for byte in secret.encode())
    return {
        "every_byte_upper_hex": every_byte,
        "every_byte_lower_hex": every_byte.lower(),
        "first_character": f"%{ord(secret[0]):02X}{quote(secret[1:], safe='')}",
        "quoted": quote(secret, safe=""),
        "quoted_with_slash": quote(secret),
        "quoted_with_equals": quote(secret, safe="/="),
        "quoted_with_plus": quote_plus(secret),
    }


@pytest.mark.slow
def test_a_secret_in_a_url_is_not_in_any_saved_file(tmp_path: Path) -> None:
    web = Web()
    spellings = url_spellings(SECRET)
    urls = [web.url(f"/{name}/{text}?q={text}") for name, text in spellings.items()]
    (tmp_path / "urls.json").write_text(json.dumps(urls))
    (tmp_path / "agent.py").write_text(AGENT)
    (tmp_path / "scrimmage.toml").write_text(CONFIG)
    result = subprocess.run(
        [SCRIMMAGE, "test"],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "PATH_SECRET": SECRET},
        capture_output=True,
        text=True,
        timeout=180,
    )
    web.stop()
    assert result.returncode == 0, result.stdout + result.stderr

    files = [path for path in (tmp_path / "scrimmage-runs").rglob("*") if path.is_file()]
    [record] = [path for path in files if path.suffix == ".jsonl"]
    lines = [json.loads(line) for line in record.read_text().splitlines()]
    recorded_paths = [line["path"] for line in lines if "path" in line]
    assert recorded_paths == [f"/{name}/{REMOVED}" for name in spellings]

    outputs = {str(path): path.read_text(errors="replace") for path in files}
    outputs |= {"stdout": result.stdout, "stderr": result.stderr}
    for name, output in outputs.items():
        assert SECRET not in output, name
        assert SECRET not in unquote(output), name


def test_only_the_secret_is_cut_out_of_a_url() -> None:
    for name, text in url_spellings(SECRET).items():
        output = redact(f"GET /v/{text}/next?x=1", scrub=(SECRET,))
        assert output == f"GET /v/{REMOVED}/next?x=1", name


def test_a_secret_is_removed_from_json_and_from_json_inside_json() -> None:
    body = json.dumps({"key": SECRET})
    for text in (body, json.dumps({"key": SECRET}, ensure_ascii=False)):
        assert json.loads(redact(text, scrub=(SECRET,))) == {"key": REMOVED}
    arguments = json.dumps({"arguments": body})  # how a model request holds a tool's arguments
    output = json.loads(redact(arguments, scrub=(SECRET,)))
    assert json.loads(output["arguments"]) == {"key": REMOVED}


def test_a_secret_is_removed_when_json_writes_its_characters_as_numbers() -> None:
    """Go writes & as \\u0026 by default, and some libraries use capital letters."""
    secret = "p&ss<wörd>"
    for text in (r"p\u0026ss\u003cw\u00f6rd\u003e", r"p\u0026ss\u003Cw\u00F6rd\u003E"):
        assert json.loads(f'"{text}"') == secret
        assert redact(text, scrub=(secret,)) == REMOVED


def test_the_longest_secret_is_removed_first() -> None:
    text = "a my-secret-token-2 b my-secret-token c"
    output = remove_values(text, ("my-secret-token", "my-secret-token-2"))
    assert output == (f"a {REMOVED} b {REMOVED} c", 2)


def test_a_text_without_the_secret_is_unchanged() -> None:
    text = f"/v/{SECRET[:-1]}/%zz"
    assert remove_values(text, (SECRET,)) == (text, 0)
    assert remove_values(text, ()) == (text, 0)


def test_a_large_text_with_many_secrets_is_cleaned_quickly() -> None:
    count = 100_000
    start = time.perf_counter()
    result = remove_values(f"x {SECRET} " * count, (SECRET,))
    seconds = time.perf_counter() - start
    assert result == (f"x {REMOVED} " * count, count)
    # It takes about 0.1 seconds.
    assert seconds < 5
