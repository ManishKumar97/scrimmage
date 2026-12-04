"""The Schemas page is built from every schema that ships, and says what each key holds."""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from conftest import doc_pages
from test_docs_examples import DOCS, EXAMPLES, FENCE, OUTPUT

ROOT = Path(__file__).parents[1]
TEMPLATES = ROOT / "packages/scrimmage/src/scrimmage/templates/quickstart"


def hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("schemas_hook", ROOT / "docs/hooks/schemas.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.design("docs.schemas_generated")
def test_every_shipped_schema_is_on_the_page_with_every_table() -> None:
    schemas = hook()
    files = schemas.shipped()
    shipped = ROOT / "packages/scrimmage/src/scrimmage/schemas"
    assert {p.name for p in files} == {p.name for p in shipped.glob("*.json")}
    page = schemas.render(files)
    for path in files:
        schema = json.loads(path.read_text())
        renderer = schemas.Renderer(path.name, schema)
        assert f"## {schema['title']}" in page
        assert f"({schemas.PUBLISHED}/{path.name})" in page
        for name, definition in schema.get("$defs", {}).items():
            if renderer.is_table(definition):
                assert f"{{#{renderer.anchor(name)}}}" in page, name
    assert schemas.MARKER in (ROOT / "docs" / schemas.PAGE).read_text()


def test_no_key_on_the_page_has_an_empty_value_column() -> None:
    page = hook().render(hook().shipped())
    rows = re.findall(r"<tr><td><code>([^<]+)</code></td><td>(.*?)</td>", page)
    assert rows
    assert [key for key, kind in rows if not kind] == []


def fences(name: str) -> list[tuple[str, str, str]]:
    """Every code block of a page: its language, its title and its text."""
    return FENCE.findall((DOCS / name).read_text())


@pytest.mark.design("docs.citations_exist")
def test_every_test_a_page_cites_exists() -> None:
    """A "Checked by" note, or a command, names tests/<file>.py::<test>; each must be real."""
    cited = {
        (page, path, name)
        for page in (str(p.relative_to(DOCS)) for p in doc_pages(DOCS))
        for path, name in re.findall(r"(tests/[\w/]+\.py)::(\w+)", (DOCS / page).read_text())
    }
    assert len({c for c in cited if c[0] == "security.md"}) >= 20
    missing = [c for c in cited if f"def {c[2]}(" not in (ROOT / c[1]).read_text()]
    assert missing == []


CONTEXT = "<!-- context -->"
# A claim's tests sit in a collapsed note under it: this line, then the tests indented by four.
CHECKED_BY = '??? note "Checked by"'
OLD_CHECKED_BY = "*Checked by:"
LIMIT = "## What Scrimmage does not protect against"
MAX_SENTENCES = 3
# The data and safety sections of the front pages. Their sentences are the pages' own.
FRONT_SECTIONS = ("Your data stays on your machine", "What a test can run")
# Sentences of the front pages that only point to a page, listed one by one.
POINTERS = {
    "Each statement above is on Safety or Security, which names its test.",
    "See Safety for what is gated, and Limits for what is not.",
}

# The blocks of each page that say nothing a test could check: a definition, advice,
# a pointer or a disclosed limit.
# Each is named by its first 60 characters, so a new marker is a change to this list.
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


class Block:
    """One paragraph, list item or table of a page: what a "statement" is."""

    def __init__(self, lines: list[str], context: bool) -> None:
        self.text = "\n".join(lines)
        self.context = context
        self.table = lines[0].lstrip().startswith("|")
        self.citation = self.text.lstrip().startswith(CHECKED_BY)

    def sentences(self) -> list[str]:
        return split_sentences(self.text)

    def tests(self) -> list[tuple[str, str]]:
        return re.findall(r"(tests/[\w/]+\.py)::(\w+)", self.text) if self.citation else []


def plain(text: str) -> str:
    """The text with its links set aside, a link's words kept, on one line."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<a id=[^>]*></a>", "", text)
    text = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", text)
    return " ".join(text.split())


def split_sentences(text: str) -> list[str]:
    """Sentences, a full stop inside a code span not counted as an end."""
    spans: list[str] = []

    def keep(found: re.Match[str]) -> str:
        spans.append(found.group(0))
        return f"\0{len(spans) - 1}\0"

    held = re.sub(r"`[^`]*`", keep, plain(text))
    parts = [part for part in re.split(r"(?<=[.!?])\s+", held) if part]
    return [re.sub(r"\0(\d+)\0", lambda m: spans[int(m[1])], part) for part in parts]


def page_blocks(text: str) -> list[Block]:
    """The blocks of a page, headings and code left out. A line of `<!-- context -->` above a
    block says it states nothing a test could check: a definition, a pointer or a how-to.
    A "Checked by" note, with the lines indented under it, is one block, in a list item too."""
    found: list[Block] = []
    chunk: list[str] = []
    marked = False
    fenced = False
    noted = ""  # the note's own indent plus four, while a note is open

    def flush() -> None:
        nonlocal marked
        if chunk:
            found.append(Block(chunk.copy(), marked))
            chunk.clear()
            marked = False

    for line in text.splitlines():
        if noted and line.startswith(noted):
            chunk.append(line)
            continue
        if noted:
            flush()
            noted = ""
        if line.strip().startswith("```"):
            flush()
            fenced = not fenced
        elif not fenced and line.strip() == CHECKED_BY:
            flush()
            chunk.append(line)
            noted = line[: len(line) - len(line.lstrip())] + "    "
        elif fenced or line.startswith("#") or not line.strip():
            flush()
        elif line.strip() == CONTEXT:
            flush()
            marked = True
        else:
            if re.match(r"(?:- |\d+\. )", line) or (
                chunk and chunk[0].startswith("|") != line.startswith("|")
            ):
                flush()
            chunk.append(line)
    flush()
    return found


def citation_problems(name: str, text: str) -> list[str]:
    """What breaks the rule: each statement block has at most three sentences and is followed,
    before the next block, by its own "Checked by" note naming a test that exists. A table is one
    block whatever its cells hold."""
    problems: list[str] = []
    blocks = page_blocks(text)
    for i, block in enumerate(blocks):
        first = plain(block.text)[:60]
        if block.text.startswith(OLD_CHECKED_BY):
            problems.append(f"{name}: a Checked by line outside a note: {first}")
        if block.citation:
            before = blocks[i - 1] if i else None
            if before is None or before.citation or before.context:
                problems.append(f"{name}: a citation with no statement before it: {first}")
            for path, test in block.tests():
                if f"def {test}(" not in (ROOT / path).read_text():
                    problems.append(f"{name}: {path}::{test} does not exist")
            if not block.tests():
                problems.append(f"{name}: a citation that names no tests/<file>.py::<test>")
            continue
        if not block.table and len(block.sentences()) > MAX_SENTENCES:
            problems.append(f"{name}: {len(block.sentences())} sentences in: {first}")
        if block.context:
            continue
        after = blocks[i + 1] if i + 1 < len(blocks) else None
        if after is None or not after.citation:
            problems.append(f"{name}: no citation after: {first}")
    return problems


def guarantees(name: str) -> str:
    """The part of a page that states what Scrimmage guarantees: from its first section to the
    list of what it does not protect against."""
    above = (DOCS / name).read_text().split(LIMIT)[0]
    return "## " + above.split("\n## ", 1)[1]


def section(text: str, heading: str) -> str:
    return text.split(f"\n## {heading}\n")[1].split("\n## ")[0]


def test_every_security_statement_has_its_own_citation_and_at_most_three_sentences() -> None:
    assert citation_problems("security.md", guarantees("security.md")) == []


def test_every_safety_statement_has_its_own_citation_and_at_most_three_sentences() -> None:
    assert citation_problems("safety.md", (DOCS / "safety.md").read_text()) == []


@pytest.mark.parametrize("name", sorted(CONTEXT_BLOCKS))
def test_the_context_blocks_of_a_page_are_the_ones_listed(name: str) -> None:
    """A marker exempts a block from its citation, so each marked block is named here. Marking
    another block, or marking all of them, fails until the list says so too."""
    text = guarantees(name) if name == "security.md" else (DOCS / name).read_text()
    marked = [plain(block.text)[:60] for block in page_blocks(text) if block.context]
    assert marked == CONTEXT_BLOCKS[name]


def test_every_sentence_of_the_front_pages_safety_sections_is_a_cited_statement() -> None:
    """The README and the index say what a test can run and where your data goes. Each sentence
    must be, word for word, in a statement block of Safety or Security that has its citation."""
    cited: set[str] = set()
    for name in ("safety.md", "security.md"):
        blocks = page_blocks((DOCS / name).read_text())
        for i, block in enumerate(blocks[:-1]):
            if not block.citation and not block.context and blocks[i + 1].citation:
                cited.update(block.sentences())
    missing = []
    # The README says where your data goes and links the rest; the home page has both sections.
    front = {ROOT / "README.md": FRONT_SECTIONS[:1], DOCS / "index.md": FRONT_SECTIONS}
    for page, headings in front.items():
        for heading in headings:
            for block in page_blocks(section(page.read_text(), heading)):
                for sentence in block.sentences():
                    if sentence not in POINTERS and sentence not in cited:
                        missing.append((page.name, sentence))
    assert missing == []


def test_the_quickstart_shows_the_example_as_it_is() -> None:
    blocks = fences("quickstart.md")
    untitled = {lang: body for lang, title, body in blocks if not title}
    # The page shows the files `scrimmage init --example` writes, as they ship in the package.
    assert untitled["toml"] == (TEMPLATES / "scrimmage.toml.tmpl").read_text()

    agent = (TEMPLATES / "acme" / "agent.py.tmpl").read_text().splitlines()
    snippet = [line for line in untitled["python"].splitlines() if line.strip() not in ("", "...")]
    assert snippet[0].startswith("# acme/agent.py")
    assert [line for line in snippet[1:] if line not in agent] == []

    # Each key a record line shows is a key the record schema allows, and real records are
    # checked against that schema in tests/test_schemas.py.
    schema = json.loads(
        (ROOT / "packages/scrimmage/src/scrimmage/schemas/record.v1.json").read_text()
    )
    defs = schema["$defs"]
    call_keys = set(defs["call"]["properties"])
    summary_keys = set(defs["summary"]["properties"]["summary"]["properties"])
    for line in untitled["json"].splitlines():
        shown_line = json.loads(re.sub(r",\s*\.\.\.\}", "}", line))
        if "summary" in shown_line:
            assert set(shown_line["summary"]) <= summary_keys, shown_line
        else:
            assert set(shown_line) <= call_keys, shown_line


def test_every_scrimmage_command_on_a_run_page_is_the_one_the_harness_runs() -> None:
    for name in EXAMPLES:
        blocks = fences(name)
        for i, (lang, title, body) in enumerate(blocks):
            if lang == "bash":
                commands = [line for line in body.splitlines() if line.startswith("scrimmage")]
                # The quickstart's install block writes the example, as the harness does first.
                ok = (
                    [],
                    ["scrimmage test"],
                    ["scrimmage check"],
                    ["scrimmage init --example order-bot"],
                )
                assert commands in ok, (name, body)
            if title == OUTPUT:
                assert blocks[i - 1][0] == "bash", (name, i)
                assert blocks[i - 1][2] in ("scrimmage test\n", "scrimmage check\n"), (name, i)


def test_the_quickstart_installs_as_the_install_page_says() -> None:
    quick = fences("quickstart.md")[0][2].splitlines()
    install = [
        line
        for lang, _, body in fences("install.md")
        if lang == "bash"
        for line in body.splitlines()
    ]
    assert "pip install scrimmage" in install
    assert "pip install scrimmage openai" in quick
    # The example comes from the installed package, so the page needs no clone and no checkout.
    assert [line for line in quick if line.startswith("scrimmage ")] == [
        "scrimmage init --example order-bot"
    ]
    assert quick.index("cd order-bot") == quick.index("scrimmage init --example order-bot") + 1
    assert "git clone" not in (DOCS / "quickstart.md").read_text()
    for line in ("python -m venv .venv", ". .venv/bin/activate"):
        assert line in install and line in quick


@pytest.mark.slow
def test_the_maintainers_notes_folder_is_not_built_into_the_site(tmp_path: Path) -> None:
    """A private/ folder under docs/ is left out of the site: no page, no word of it."""
    pytest.importorskip("mkdocs")
    docs = tmp_path / "docs"
    shutil.copytree(ROOT / "docs", docs, ignore=shutil.ignore_patterns("private"))
    (docs / "private").mkdir()
    (docs / "private" / "secret.md").write_text("# Notes\n\nzebracrossing12345\n")
    config = (ROOT / "mkdocs.yml").read_text()
    config = config.replace("docs_dir: docs", f"docs_dir: {docs}")
    config = config.replace("site_dir: site", f"site_dir: {tmp_path / 'site'}")
    config = config.replace("docs/hooks/schemas.py", str(ROOT / "docs/hooks/schemas.py"))
    for folder in ("tests/k8s", "tests/compose"):  # the folders pages include files from
        config = config.replace(f"- {folder}\n", f"- {ROOT / folder}\n")
    (tmp_path / "mkdocs.yml").write_text(config)
    run = subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-f", str(tmp_path / "mkdocs.yml")],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert run.returncode == 0, run.stderr
    built = [p for p in (tmp_path / "site").rglob("*") if p.is_file()]
    assert built
    assert [p for p in built if "private" in p.relative_to(tmp_path / "site").parts] == []
    assert [p for p in built if b"zebracrossing12345" in p.read_bytes()] == []
