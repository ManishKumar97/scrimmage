"""Test the docs site: its Schemas page, its citations of tests, its quickstart and its build."""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

import pytest

from conftest import doc_pages
from test_docs_examples import EXAMPLES, FENCE, OUTPUT

ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs"
SCHEMAS = ROOT / "packages/scrimmage/src/scrimmage/schemas"
TEMPLATES = ROOT / "packages/scrimmage/src/scrimmage/templates/quickstart"

# Safety and Security name a test under each statement. This line above a block says that the
# block has nothing a test could check.
CONTEXT = "<!-- context -->"
MAX_SENTENCES = 3
# The blocks marked as context, by their first 60 characters. A new mark must be added here.
CONTEXT_BLOCKS = {
    "security.md": [
        "HMAC-SHA256 is a standard way to prove that a message came f",
        "What the signing protects against is limited. Any process th",
        "It follows that records are not tamper-proof against the age",
        "TLS protects what crosses the control channel against a read",
        "What the runner's requests to the service expose is on A ser",
        "SIGKILL gives a runner no chance to clean up, so after one, ",
        "When you start the service yourself, it runs before and afte",
        "Every container in the pod shares the group, so every contai",
        "The service token is the one in the service's token file, wh",
        "In a cluster the runner runs as a Job and the agent as a Dep",
        "The tests run Calico, which enforces them; a network plugin ",
        "The Kubernetes tests cited below run on a kind cluster; the ",
        "Keep untrusted processes off the nodes that run these pods: ",
        "The runner's requests to the agent stay `http://`, so reques",
        "With cert-manager, the option for a team that already runs i",
        "Keep the authority's key and its Issuer in `scrimmage-pki` a",
        "Besides that mistake, a recording can still name a key from ",
        "These are pattern matches, a heuristic: they remove secrets ",
        "Delete old records yourself, and keep them where you would k",
        "The rules below say where a form field, a name or a JSON tex",
        "JSON inside other text, as in `Result: {...}`, or across NDJ",
        "Redaction is a heuristic on known shapes.",
        "The cap can still be passed:",
        "See The budget.",
    ],
    "safety.md": [
        "A test runs your agent many times. A tool that changes data,",
        "The calls it does not gate are on Limits.",
        "This page has the rules each gate applies, call by call. Whe",
        "Your code, or a framework, might swallow that error and carr",
        "A real tool call running in one of them is cut off where it ",
        "The fix is the same: call the tool through its module when t",
        "What neither check finds is on Limits.",
        "What else a model request carries is checked as follows:",
        "A raw socket is not gated.",
        "A raw socket, pycurl or grpc is not reported at all. See Lim",
        "Some of the requests that pass can still do harm. `resources",
        "If a stray one would do real harm, point the test at a serve",
        "A call made before the second server was listed or called go",
        "A start made from outside Python, such as `env -i python x` ",
        "The exceptions are all in Limits and Limits.",
        "A web request or an MCP call from a program on another Pytho",
        "Their contents at pickling time are not checked: an item a r",
        "Any other way to reach another process is not gated, such as",
        "List a program only if every way the agent can call it is sa",
        "Which faults send nothing, and the tests that check it, are ",
        "See The budget.",
        "They stop accidents, not a coding agent with a shell; see Dr",
        "Otherwise a typo such as `refund_ordr` would leave the real ",
        "It runs inside your program, so it cannot stop code written ",
        "If one stray call to a tool would do real harm, make that to",
        "The probe has no tool list yet, so a plain tool function you",
        "A program your code starts before that request, or after a p",
        "What switches the SDK on, and the tests that check it, are o",
        "`function` names code that runs, so treat `scrimmage.toml` l",
        "What they keep, what is removed from them, and what is not, ",
        "`scrimmage record` writes replies from your real systems int",
        "See Recording replies.",
    ],
}

# Sentences of the front pages that only point to another page.
POINTERS = {
    "Each statement above is on Safety or Security, which names its test.",
    "See Safety for what is gated, and Limits for what is not.",
}


class Block(NamedTuple):
    """A paragraph, a list item or a table."""

    kind: str  # "statement", "citation" or "context"
    text: str


def plain(text: str) -> str:
    """Return the text on one line, with no list mark and only the words of each link."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<a id=[^>]*></a>", "", text)
    text = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", text)
    return " ".join(text.split())


def sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", plain(text))


def read_blocks(text: str) -> list[Block]:
    """Split a page into blocks, without its headings and code."""
    text = re.sub(r"^ *```.*?^ *```$", "", text, flags=re.M | re.S)
    text = re.sub(r"^#.*", "", text, flags=re.M)
    blocks = []
    for paragraph in re.split(r"\n\s*\n", text.strip()):
        # A list item, a context mark and a table each start a new block.
        starts = r"(?<!-->)\n(?=- |\d+\. |\s*<!-- context)|(?<![|>])\n(?=\|)"
        for part in re.split(starts, paragraph):
            body = part.strip()
            if body.startswith(CONTEXT):
                blocks.append(Block("context", body.removeprefix(CONTEXT).strip()))
            elif body.startswith('??? note "Checked by"'):
                blocks.append(Block("citation", body))
            else:
                blocks.append(Block("statement", body))
    return blocks


def checked_blocks(page: str) -> list[Block]:
    """Return the blocks of a page that must each be a cited statement or marked as context."""
    text = (DOCS / page).read_text()
    if page == "security.md":
        text = text.split("\n## What Scrimmage does not protect against")[0]
        text = text[text.index("\n## ") :]
    return read_blocks(text)


def section(text: str, heading: str) -> str:
    return text.split(f"\n## {heading}\n")[1].split("\n## ")[0]


def code_blocks(page: str) -> list[tuple[str, str, str]]:
    """Return the language, the title and the text of every code block of a page."""
    return FENCE.findall((DOCS / page).read_text())


def test_the_schemas_page_shows_every_shipped_schema() -> None:
    spec = importlib.util.spec_from_file_location("schemas_hook", DOCS / "hooks/schemas.py")
    assert spec and spec.loader
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)

    page = hook.render(hook.shipped())
    for path in SCHEMAS.glob("*.json"):
        schema = json.loads(path.read_text())
        renderer = hook.Renderer(path.name, schema)
        assert f"## {schema['title']}" in page
        assert f"({hook.PUBLISHED}/{path.name})" in page
        for name, definition in schema.get("$defs", {}).items():
            if renderer.is_table(definition):
                assert f"{{#{renderer.anchor(name)}}}" in page, name

    keys = re.findall(r"<tr><td><code>([^<]+)</code></td><td>(.*?)</td>", page)
    assert keys
    assert [key for key, value in keys if not value] == []
    # The build puts the page where this mark is.
    assert hook.MARKER in (DOCS / hook.PAGE).read_text()


def test_every_test_a_page_cites_exists() -> None:
    missing = []
    for page in doc_pages(DOCS):
        for path, test in re.findall(r"(tests/[\w/]+\.py)::(\w+)", page.read_text()):
            if f"def {test}(" not in (ROOT / path).read_text():
                missing.append((page.name, path, test))
    assert missing == []


@pytest.mark.parametrize("page", CONTEXT_BLOCKS)
def test_every_safety_and_security_statement_names_its_test(page: str) -> None:
    blocks = checked_blocks(page)
    for block in blocks:
        if block.kind == "citation":
            assert re.search(r"tests/[\w/]+\.py::\w+", block.text), block.text
        elif not block.text.startswith("|"):
            assert len(sentences(block.text)) <= MAX_SENTENCES, block.text

    edge = Block("context", "")
    for block, after in pairwise([edge, *blocks, edge]):
        # A citation follows every statement, and nothing else.
        assert (block.kind == "statement") == (after.kind == "citation"), (block, after)

    context = [plain(block.text)[:60] for block in blocks if block.kind == "context"]
    assert context == CONTEXT_BLOCKS[page]


def test_the_front_pages_repeat_cited_statements_word_for_word() -> None:
    cited: set[str] = set()
    for page in ("safety.md", "security.md"):
        for block, after in pairwise(read_blocks((DOCS / page).read_text())):
            if block.kind == "statement" and after.kind == "citation":
                cited.update(sentences(block.text))

    readme, home = (ROOT / "README.md").read_text(), (DOCS / "index.md").read_text()
    front = [
        section(readme, "Your data stays on your machine"),
        section(home, "Your data stays on your machine"),
        section(home, "What a test can run"),
    ]
    shown = {s for text in front for block in read_blocks(text) for s in sentences(block.text)}
    assert shown - cited - POINTERS == set()


def test_the_quickstart_shows_the_files_that_init_writes() -> None:
    shown = {lang: body for lang, title, body in code_blocks("quickstart.md") if not title}
    assert shown["toml"] == (TEMPLATES / "scrimmage.toml.tmpl").read_text()

    # The page shows a part of the agent, with "..." for what it leaves out.
    agent = (TEMPLATES / "acme/agent.py.tmpl").read_text().splitlines()
    first, *lines = shown["python"].splitlines()
    assert first.startswith("# acme/agent.py")
    assert [line for line in lines if line.strip() != "..." and line not in agent] == []


def test_the_quickstart_shows_record_lines_with_real_keys() -> None:
    shown = {lang: body for lang, title, body in code_blocks("quickstart.md") if not title}
    defs = json.loads((SCHEMAS / "record.v1.json").read_text())["$defs"]
    for line in shown["json"].splitlines():
        record = json.loads(line.replace(", ...}", "}"))
        if "summary" in record:
            allowed = defs["summary"]["properties"]["summary"]["properties"]
            assert record["summary"].keys() <= allowed.keys()
        else:
            assert record.keys() <= defs["call"]["properties"].keys()


def test_the_quickstart_installs_as_the_install_page_says() -> None:
    install = "\n".join(body for lang, _, body in code_blocks("install.md") if lang == "bash")
    steps = code_blocks("quickstart.md")[0][2]
    for step in ("python -m venv .venv\n. .venv/bin/activate\n", "pip install scrimmage"):
        assert step in install
        assert step in steps
    assert "pip install scrimmage openai\n" in steps
    # The example comes with the package, so the reader needs no copy of the repository.
    assert "scrimmage init --example order-bot\ncd order-bot\n" in steps
    assert "git clone" not in (DOCS / "quickstart.md").read_text()


def test_an_example_page_shows_only_commands_its_test_runs() -> None:
    commands = {"scrimmage test", "scrimmage check", "scrimmage init --example order-bot"}
    for page in EXAMPLES:
        blocks = code_blocks(page)
        for lang, _, body in blocks:
            if lang == "bash":
                shown = [line for line in body.splitlines() if line.startswith("scrimmage")]
                assert len(shown) <= 1, page
                assert set(shown) <= commands, page
        for (_, _, command), (_, title, _) in pairwise(blocks):
            if title == OUTPUT:
                assert command in ("scrimmage test\n", "scrimmage check\n"), page


@pytest.mark.slow
def test_the_maintainers_notes_folder_is_not_built_into_the_site(tmp_path: Path) -> None:
    """The strict build also fails on a broken link and on a page that is not in the menu."""
    docs, site = tmp_path / "docs", tmp_path / "site"
    shutil.copytree(DOCS, docs, ignore=shutil.ignore_patterns("private"))
    (docs / "private").mkdir()
    (docs / "private/secret.md").write_text("# Notes\n\nzebracrossing12345\n")
    # The hook finds the schemas from its own place, so it is used from the repository.
    settings = (ROOT / "mkdocs.yml").read_text()
    settings = settings.replace("docs/hooks/schemas.py", str(DOCS / "hooks/schemas.py"))
    for folder in ("tests/k8s", "tests/compose"):  # pages include files from them
        settings = settings.replace(f"- {folder}\n", f"- {ROOT / folder}\n")
    (tmp_path / "mkdocs.yml").write_text(settings)

    command = [sys.executable, "-m", "mkdocs", "build", "--strict"]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr

    files = [path for path in site.rglob("*") if path.is_file()]
    assert site / "index.html" in files
    assert not (site / "private").exists()
    assert [path for path in files if b"zebracrossing12345" in path.read_bytes()] == []
