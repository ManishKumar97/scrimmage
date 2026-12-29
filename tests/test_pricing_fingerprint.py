"""The script that notices when the prices on OpenAI's pricing page change."""

import html
import re
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).parent.parent / "tools"
STANDARD = '{"tier":[0,"standard"],"rows":[1,[[1,[[0,"model-a"],[0,1],[0,0.5]]]]]}'
BATCH = '{"tier":[0,"batch"],"rows":[1,[[1,[[0,"model-a"],[0,0.5],[0,0.25]]]]]}'


def page(*tables: str, before: str = "") -> str:
    """A page laid out as OpenAI's is, with one element that is not a pricing table."""
    elements = ['{"page":[0,{"path":[0,"/api/docs/pricing"]}]}', *tables]
    islands = "".join(
        f'<astro-island uid="x" props="{html.escape(props)}"></astro-island>' for props in elements
    )
    return f"<html>{before}<body>{islands}</body></html>"


def fingerprint(text: str, argument: str = "-") -> subprocess.CompletedProcess[str]:
    """Run the script. By default it reads the page from its input."""
    command = [sys.executable, TOOLS / "pricing_fingerprint.py", argument]
    return subprocess.run(command, input=text, capture_output=True, text=True, timeout=60)


@pytest.mark.slow
def test_only_a_change_in_the_tables_changes_the_fingerprint(tmp_path: Path) -> None:
    result = fingerprint(page(STANDARD, BATCH))
    assert result.returncode == 0
    assert re.fullmatch(r"[0-9a-f]{64}\n", result.stdout)

    assert fingerprint(page(BATCH, STANDARD)).stdout == result.stdout
    banner = '<script src="/app.abc123.js"></script><p>new banner</p>'
    assert fingerprint(page(STANDARD, BATCH, before=banner)).stdout == result.stdout
    new_price = page(STANDARD.replace("[0,1]", "[0,1.01]"), BATCH)
    assert fingerprint(new_price).stdout != result.stdout

    file = tmp_path / "page.html"
    file.write_text(page(STANDARD, BATCH))
    assert fingerprint("", str(file)).stdout == result.stdout


@pytest.mark.slow
def test_a_page_with_no_pricing_table_is_an_error() -> None:
    result = fingerprint(page())
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "page shape changed\n"


def test_the_saved_fingerprint_is_a_hash_and_a_date() -> None:
    saved = (TOOLS / "pricing-fingerprint.txt").read_text()
    assert re.fullmatch(r"[0-9a-f]{64} \d{4}-\d{2}-\d{2}\n", saved)
