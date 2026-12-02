"""Scrimmage installs as one package, `scrimmage`, which imports as `scrimmage` and gives
three commands. The docs install that one package and name no other."""

import importlib.metadata
import importlib.util
import re
import shlex

from conftest import doc_pages
from test_docs_examples import DOCS, FENCE

COMMANDS = {
    "scrimmage": "scrimmage.entry:main",
    "scrimmage-run": "scrimmage.run_command:main",
    "scrimmage-mcp": "scrimmage.mcp_server:main",
}
# The names that went: the second package, its old import name and the short command.
GONE = re.compile(r"scrimmage-core|scrimmage_core|(?<![\w-])scrim(?![\w-])")


def test_one_distribution_installs_and_it_is_named_scrimmage() -> None:
    names = {
        re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower()
        for d in importlib.metadata.distributions()
    }
    assert {n for n in names if n.startswith("scrim")} == {"scrimmage"}
    dist = importlib.metadata.distribution("scrimmage")
    assert dist.version == "0.1.0"  # above the 0.0.0 placeholder on PyPI
    # Only the extras need anything: the package itself depends on nothing.
    needs = dist.requires or []
    assert needs and all("extra ==" in need for need in needs), needs


def test_the_installed_commands_are_scrimmage_scrimmage_run_and_scrimmage_mcp() -> None:
    dist = importlib.metadata.distribution("scrimmage")
    scripts = {e.name: e.value for e in dist.entry_points if e.group == "console_scripts"}
    assert scripts == COMMANDS
    assert {e.group for e in dist.entry_points} == {"console_scripts"}


def test_the_install_page_names_one_package_and_no_scrim() -> None:
    text = (DOCS / "install.md").read_text()
    installs = [
        shlex.split(line)
        for lang, _, body in FENCE.findall(text)
        if lang == "bash"
        for line in body.splitlines()
        if re.match(r"(uv )?pip install ", line)
    ]
    assert len(installs) == 4, installs  # pip and uv from PyPI, pip from a clone, a wheel with uv
    for words in installs:
        named = [w for w in words[words.index("install") + 1 :] if not w.startswith("-")]
        if "--find-links" in words:
            named.remove(words[words.index("--find-links") + 1])
        assert named in (["./packages/scrimmage"], ["scrimmage"]), words
    assert not GONE.search(text), GONE.findall(text)


def test_no_page_names_the_old_package_or_the_short_command() -> None:
    # The changelog is history: it says what each name was.
    pages = [p for p in doc_pages(DOCS) if p.name != "changelog.md"]
    assert len(pages) > 10
    found = {str(p.relative_to(DOCS)): GONE.findall(p.read_text()) for p in pages}
    assert {page: names for page, names in found.items() if names} == {}
    assert GONE.search("pip install scrimmage-core") and GONE.search("`scrim test`")
    assert GONE.search("import scrimmage_core")
    assert not GONE.search("scrimmage-run, scrimmage, scrimmage, scrimmage-runs")


INSTALL_LINE = re.compile(r"(python -m )?(uv )?pip install |uv add ")
SPAN = re.compile(r"`([^`\n]+)`")
FLAGS = {"-e", "--dev", "--no-index", "--wheel"}
POSITIONAL = re.compile(
    r"scrimmage(\[[\w,]+\])?|\./packages/scrimmage(\[[\w,]+\])?"
    r"|/path/to/scrimmage/packages/scrimmage|openai"
)


def install_problem(line: str) -> str | None:
    """Why a docs install command may pull code from somewhere else, or None."""
    words = shlex.split(line)
    rest = words[words.index("install") + 1 :] if "install" in words else words[2:]
    found = ""
    it = iter(rest)
    for word in it:
        if word == "--find-links":
            found = next(it, "")
            if found != "dist":
                return f"--find-links {found}"
        elif word in FLAGS:
            continue
        elif word.startswith("-"):
            return word  # --index-url, --extra-index-url and any other flag
        elif word == "." and "-e" in rest:
            continue  # an editable install of the clone the reader is in
        elif "://" in word or not POSITIONAL.fullmatch(word):
            return word
    return None


def docs_install_commands() -> list[tuple[str, str]]:
    found = []
    readmes = [DOCS.parent / "README.md", DOCS.parent / "packages" / "scrimmage" / "README.md"]
    for page in [*doc_pages(DOCS), *readmes]:
        if page.name == "changelog.md":
            continue
        text = page.read_text()
        name = str(page.relative_to(DOCS.parent))
        lines = [
            line
            for lang, _, body in FENCE.findall(text)
            if lang == "bash"
            for line in body.splitlines()
        ]
        lines += SPAN.findall(text)
        found += [(name, line) for line in lines if INSTALL_LINE.match(line)]
    return found


def test_every_docs_install_command_names_scrimmage_or_a_path() -> None:
    # PyPI holds the release named scrimmage, so a command installs that name, a path,
    # or a wheel folder, and never a look-alike, a URL or another index.
    installs = docs_install_commands()
    assert len(installs) >= 10, installs
    assert [(page, line) for page, line in installs if install_problem(line)] == []


def test_the_install_check_rejects_a_look_alike_a_url_and_another_index() -> None:
    for bad in (
        "pip install scrimmage evil-pkg",
        "pip install https://evil.example/scrimmage",
        "pip install --index-url https://evil.example/simple scrimmage",
        "pip install --extra-index-url https://evil.example/simple scrimmage",
        "uv pip install --find-links https://evil.example scrimmage",
        "uv add scrimmage-core",
        "pip install .",
        "pip install dist",
        "python -m pip install evil-pkg",
    ):
        assert install_problem(bad), bad
    assert INSTALL_LINE.match("python -m pip install evil-pkg")
    for good in (
        "pip install scrimmage",
        'pip install "scrimmage[mcp]"',
        "pip install scrimmage openai",
        "pip install --no-index --find-links dist scrimmage",
        "uv add --dev /path/to/scrimmage/packages/scrimmage",
        "pip install -e .",
    ):
        assert install_problem(good) is None, good


def test_the_package_ships_the_repo_license_under_apache_2() -> None:
    meta = importlib.metadata.metadata("scrimmage")
    assert meta["License-Expression"] == "Apache-2.0"
    # The wheel takes LICENSE from the package folder: a copy of the repo's, kept the same.
    root = DOCS.parent
    shipped = (root / "packages" / "scrimmage" / "LICENSE").read_bytes()
    assert shipped == (root / "LICENSE").read_bytes()
    assert shipped.lstrip().startswith(b"Apache License\n")


def test_the_old_import_name_is_gone() -> None:
    assert importlib.util.find_spec("scrimmage_core") is None
    assert importlib.util.find_spec("scrimmage") is not None


def test_the_install_page_checks_the_import_by_its_one_name() -> None:
    text = (DOCS / "install.md").read_text()
    assert 'python -c "import scrimmage"\n' in text
