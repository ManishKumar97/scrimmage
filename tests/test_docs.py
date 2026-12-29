"""Test that the docs name every setting, fault, outcome and exit code, and say nothing false."""

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import EXAMPLE, doc_pages
from k8s import cluster as kubernetes
from scrimmage import (
    asgi_gate,
    cli,
    config,
    judge,
    mcp_gate,
    outcomes,
    render,
    runner,
    suggest,
)

ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs"
PACKAGE = ROOT / "packages/scrimmage"
SCHEMAS = PACKAGE / "src/scrimmage/schemas"
CLI_SCHEMA = json.loads((SCHEMAS / "cli.v1.json").read_text())
SETTINGS_SCHEMA = json.loads((SCHEMAS / "scrimmage-toml.v1.json").read_text())

# The exit codes each command can end with.
EXIT_CODES = {
    **cli.EXITS,
    "prices update": (0, 2, 3),
    "cert": (0, 2),
    "schema": (0,),
    "path": (0, 2),
}

# What a page must keep saying about safety, money, secrets and what Scrimmage cannot do.
# Each entry is the shortest text that carries the statement.
STATEMENTS = {
    "safety.md": [
        "`unreadable_model`",
        "request whose body Scrimmage cannot read is refused",
        "does not cover a call that misses a mock with `args`",
        "There is no matching on arguments",
        "`process:kubectl` lets `kubectl delete` through",
        "`JoinableQueue`",
        "`put_nowait`",
        "`send_bytes`",
        "`InterpreterPoolExecutor.submit`",
        "resource tracker",
        "never serves starts no tracker",
    ],
    "security.md": [
        "can together pass the cap",
        "rewrites the private parts of Python's objects or of Scrimmage's own",
        "replayed once to each other worker within 60 seconds",
    ],
    "limits/model.md": ["runs a listed real write twice"],
    "recording.md": ["No rule can promise there is none"],
    "init.md": [
        "`--json` never turns it on",
        "refused before it is sent",
        "imports nothing",
        "called before the first model request that offers tools runs for real",
        "never runs its own guess",
        "`urllib` or a `curl` subprocess",
        "A script entry point is never probed",
        "such as `pycurl`, runs, and so does a subprocess",
        "on any host",
    ],
    "show.md": [
        "not customer data",
        "can hold customer data",
        "may be sent to that agent's model provider",
    ],
    "mcp-server.md": [
        "not a boundary against a coding agent with a shell",
        "never `test` or `record`",
        "goes to that agent's model provider",
        "approves whatever the config's entry point does now",
        "carries the recorded responses of real tools word for word",
        "does not remove customer data",
        "On a system with no `/proc`",
        "over stdio only",
        "No client has been checked against this server",
    ],
    "ci.md": [
        "names code that Scrimmage imports and runs",
        "runs that pull request's code, with every secret the job holds",
        "`pull_request_target`",
        "`workflow_run`",
        "`issue_comment`",
        "`pull_request_review_comment`",
        "checks out a pull request's head while the job holds secrets",
    ],
}

# The files that the Kubernetes tests apply and kubernetes.md shows.
# The fake model and the agent for the egress test exist only for the tests.
K8S = ROOT / "tests/k8s"
K8S_FILES = [
    *(
        path
        for path in (K8S / "manifests").glob("*.yaml")
        if path.name not in ("fake-model.yaml", "agent-egress.yaml")
    ),
    K8S / "pki-authority.yaml",
    K8S / "pki-control.yaml",
    K8S / "scrimmage.toml",
]

CLAIM_PAGES = [
    "README.md",
    "packages/scrimmage/README.md",
    "docs/index.md",
    "docs/safety.md",
    "docs/security.md",
    "docs/concepts/tests.md",
    "docs/concepts/calls.md",
    "docs/concepts/judging.md",
    "docs/concepts/budget.md",
    "docs/concepts/results.md",
    "docs/quickstart.md",
]
CLAIM_WORDS = ("never runs", "is refused", "is held", "never reaches")
GATE_LINK = re.compile(r"concepts/calls(\.md|/)#gate\b|(?<![\w/])calls\.md#gate\b")
# Sentences with a claim word that are not about a call, each with what it is about.
NOT_A_GATED_CALL = {
    "A request whose time is more than 60 seconds": "the control channel's clock check",
    "A nonce used before is refused": "the control channel's replay check",
    "address that is not loopback with no `control_tls` is refused": "a settings mistake",
    "A pod that breaks the standard is refused": "Kubernetes admission, not a call",
    "refused with `401 clock`": "the control channel's clock check",
    "A header the token made is good for 60 seconds": "the control channel's clock check",
    "last batch with no digest is refused": "the control channel's digest check",
    "An edit to a string that holds a removed secret": "the redaction rule for edits",
    "`control_tls` without `control` is refused too": "a settings mistake",
    "a flood of forged headers costs one HMAC each": "the service's header check",
}


def page(name: str) -> str:
    return (DOCS / name).read_text()


def table_rows(text: str) -> list[list[str]]:
    """Return the cells of every table row in the text."""
    lines = [line for line in text.splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]


def json_pages() -> str:
    names = ("result", "commands", "records")
    return "\n".join(page(f"reference/json/{name}.md") for name in names)


def walk(node: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], dict[str, Any]]]:
    """Yield every object in a JSON schema, with the keys that lead to it."""
    if isinstance(node, dict):
        yield path, node
        for key, value in node.items():
            yield from walk(value, (*path, key))
    elif isinstance(node, list):
        for item in node:
            yield from walk(item, path)


def claim_sentences(name: str) -> list[str]:
    lines = (ROOT / name).read_text().splitlines()
    return [part for line in lines for part in re.split(r"(?<=\.) ", line) if part.strip()]


def says_gated(sentence: str) -> bool:
    return bool(re.search(r"(?<!\bnot )\bgated\b", sentence.lower()))


def setting_names(parts: list[str]) -> set[str]:
    """Return the keys that these parts of the schema of scrimmage.toml define."""
    schemas = [SETTINGS_SCHEMA["$defs"][part] for part in parts]
    return {key for _, node in walk(schemas) for key in node.get("properties", {})}


@pytest.mark.parametrize(
    ("pages", "parts"),
    [
        (["agent", "service"], ["agent", "price", "tier_price", "long_price"]),
        (["test"], ["test"]),
        (["mock"], ["tool_mock", "mcp_mock", "web_mock"]),
        (["fault"], ["tool_fault", "mcp_fault", "web_fault", "model_fault"]),
    ],
    ids=["agent", "test", "mock", "fault"],
)
def test_every_setting_has_one_row_on_its_page(pages: list[str], parts: list[str]) -> None:
    text = "\n".join(page(f"reference/config/{name}.md") for name in pages)
    documented = re.findall(r"^\| `([a-z0-9_]+)` \|", text, re.M)
    assert sorted(documented) == sorted(setting_names(parts))


def test_a_cell_of_a_configuration_table_holds_at_most_two_sentences() -> None:
    for path in (DOCS / "reference/config").glob("*.md"):
        for row in table_rows(path.read_text()):
            for cell in row:
                assert len(re.findall(r"[.!?](?:\s+|$)", cell)) <= 2, (path.name, cell)


def test_each_fault_has_one_row_and_only_on_the_faults_page() -> None:
    found = []
    for path in doc_pages(DOCS):
        text = path.read_text()
        # This section says what a fault looks like on each provider. It is not a list of faults.
        text = re.sub(r"\n## A reply that comes back wrong\n.*?(?=\n## |\Z)", "", text, flags=re.S)
        for name in re.findall(r"^\| `([^`]+)` \|", text, re.M):
            # The rows of these two show a value, as in "status N". Alone they are other fields.
            if with_value := re.fullmatch(r"(status|slow) (?:N|\d+)s?", name):
                found.append((path.name, with_value[1]))
            elif name in config.FAULTS and name not in ("status", "slow"):
                found.append((path.name, name))
    assert sorted(found) == sorted(("faults.md", fault) for fault in config.FAULTS)


def test_every_mcp_method_that_is_let_through_is_documented() -> None:
    assert [method for method in mcp_gate.PASSES if f"`{method}`" not in page("mcp.md")] == []


def test_the_result_table_and_every_outcome_are_documented() -> None:
    results, judging = page("concepts/results.md"), page("concepts/judging.md")
    assert re.search(r"^" + " +".join(render.HEAD) + "$", results, re.M)
    assert judge.EMPTY in judging
    for outcome in outcomes.OUTCOMES:
        assert f"| {outcome} |" in results
        assert f"| {outcome}" in judging


def test_the_exit_codes_of_every_command_are_documented() -> None:
    every_command = page("reference/exit-codes.md")
    for command, codes in EXIT_CODES.items():
        row = re.search(rf"^\| \[`scrimmage {command}`\].*", every_command, re.M)
        assert row, command
        meanings = table_rows(row[0])[0][1:]
        assert tuple(code for code, meaning in enumerate(meanings) if meaning) == codes, command

        own_page = page(f"reference/cli/scrimmage-{command.replace(' ', '-')}.md")
        if command != "schema":  # it always exits with 0, so its page has no table
            assert tuple(map(int, re.findall(r"^\| (\d) \|", own_page, re.M))) == codes, command

    json_rows = table_rows(page("reference/json/result.md"))
    for command, codes in cli.EXITS.items():
        names = [f"`{cli.STATUS[code]}`" if code in codes else "" for code in range(4)]
        assert [f"`{command}`", *names] in json_rows


def test_every_json_field_and_value_is_documented() -> None:
    fields: set[str] = set()
    values: dict[str, set[str]] = {}
    for path, node in walk(CLI_SCHEMA):
        fields.update(node.get("properties", {}))
        # The kinds of a finding are on their own page.
        if "enum" in node and not {"findings", "findings_changed"} & set(path):
            field = next(key for key in reversed(path) if key not in ("items", "anyOf", "oneOf"))
            values.setdefault(field, set()).update(map(str, node["enum"]))
    assert [field for field in sorted(fields) if f"`{field}`" not in json_pages()] == []

    documented: dict[str, set[str]] = {}
    section = page("reference/json/records.md").split("## Values that can grow")[1]
    for field, listed, unknown_value in table_rows(section)[2:]:
        assert unknown_value == "read as other"
        name = field.split("`")[1]
        documented.setdefault(name, set()).update(re.findall(r"`([^`]+)`", listed))
    assert documented == values


def test_the_show_page_lists_every_suggestion_code() -> None:
    assert [code for code in suggest.CODES if f"| `{code}` |" not in page("show.md")] == []


@pytest.mark.parametrize("name", STATEMENTS)
def test_a_page_still_states_its_safety_facts_and_limits(name: str) -> None:
    text = " ".join(page(name).split())
    assert [statement for statement in STATEMENTS[name] if statement not in text] == []


def test_the_service_protocol_page_matches_the_gate() -> None:
    text = page("reference/service-protocol.md")
    assert f"asks again for up to {runner.READY_S:g} seconds" in text

    source = Path(asgi_gate.__file__).read_text()
    codes = set(re.findall(r'Unavailable\("([a-z-]+)"\)', source))
    codes |= {*asgi_gate.CLAIM_REFUSALS.values(), asgi_gate.NO_SUCH_RUN}
    section = text.split("## When the gate answers 503")[1]
    assert set(re.findall(r"^\| `([a-z-]+)` \|", section, re.M)) == codes


def included_files(name: str) -> list[Path]:
    """Return the files a page includes. The strict docs build fails when one does not exist."""
    names = re.findall(r'^\s*--8<-- "([^"]+)"$', page(name), re.M)
    folders = [ROOT / "tests/k8s", ROOT / "tests/compose"]
    return [folder / name for name in names for folder in folders if (folder / name).is_file()]


def test_a_page_can_include_only_files_of_the_two_test_folders() -> None:
    settings = (ROOT / "mkdocs.yml").read_text().split("pymdownx.snippets:\n")[1].split("\n\n")[0]
    assert re.findall(r"^ +- (\S+)$", settings, re.M) == ["tests/k8s", "tests/compose"]
    assert "restrict_base_path: true" in settings
    assert "check_paths: true" in settings


def test_the_docker_page_shows_the_tested_compose_file() -> None:
    assert included_files("agents/docker.md") == [ROOT / "tests/compose/service/compose.yaml"]


def test_the_kubernetes_pages_show_the_tested_files() -> None:
    pages = ("agents/kubernetes.md", "agents/kubernetes-secrets.md")
    shown = [path for name in pages for path in included_files(name)]
    assert sorted(shown) == sorted(K8S_FILES)


def certificate_commands() -> str:
    """Return the commands on the secrets page that make the certificate."""
    section = (
        page("agents/kubernetes-secrets.md").split("\n## The certificate\n")[1].split("\n#")[0]
    )
    return section.split("```bash\n")[1].split("```")[0]


def test_the_certificate_commands_are_the_ones_the_cluster_tests_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ran: list[list[str]] = []

    def record_only(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(kubernetes, "run", record_only)
    cluster = kubernetes.Cluster("2")
    cluster.control_secrets("ns1")
    ran[0][0] = "scrimmage"  # the cluster tests give its full path
    tested = " && ".join(shlex.join(command) for command in ran)
    tested = tested.replace(str(cluster.folder / "cert-ns1"), ".scrimmage-cert")
    tested = tested.replace("ns1", "$NS")

    shown = certificate_commands().replace("\\\n", " ").splitlines()
    cleanup = "rm -rf .scrimmage-cert"
    expected = ["NS=my-test", cleanup, tested, cleanup]
    assert [shlex.split(line) for line in shown] == [shlex.split(line) for line in expected]


@pytest.mark.slow
def test_the_certificate_commands_remove_the_key_when_a_create_fails(tmp_path: Path) -> None:
    commands, work = tmp_path / "bin", tmp_path / "work"
    commands.mkdir()
    work.mkdir()
    fakes = {
        "scrimmage": 'mkdir "${@: -1}" && touch "${@: -1}/server.key"',
        # The second create fails.
        "kubectl": 'echo "$3" >> ../created.log; [ "$3" != generic ]',
    }
    for name, body in fakes.items():
        (commands / name).write_text(f"#!/bin/bash\n{body}\n")
        (commands / name).chmod(0o755)
    (work / ".scrimmage-cert").mkdir()  # a folder left by an earlier try

    env = {**os.environ, "PATH": f"{commands}:{os.environ['PATH']}"}
    subprocess.run(["bash", "-c", certificate_commands()], cwd=work, env=env, check=True)
    assert (tmp_path / "created.log").read_text() == "tls\ngeneric\n"
    assert not (work / ".scrimmage-cert").exists(), "the key was left on disk"


def test_the_readme_on_pypi_shows_a_valid_test_and_no_old_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    readme = (PACKAGE / "README.md").read_text()
    assert "\N{EM DASH}" not in readme
    old_names = ("scrimmage-core", "scrimmage_core", "derail", "faultline")
    assert [name for name in old_names if name in readme.lower()] == []

    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("__pycache__"))
    (block,) = re.findall(r"```toml\n(.*?)```", readme, re.S)
    (project / "scrimmage.toml").write_text(block)
    assert cli.main(["check", str(project / "scrimmage.toml")]) == 0
    assert "2 rows" in capsys.readouterr().out  # the baseline and one fault


def test_the_ci_workflow_keeps_secrets_from_a_fork() -> None:
    (sample,) = re.findall(r"```yaml\n(.*?)```", page("ci.md"), re.S)
    (example,) = re.findall(r'```yaml title="[^"]+"\n(.*?)```', page("examples/ci.md"), re.S)
    assert example == sample

    assert "|| true" not in sample
    workflow = yaml.safe_load(sample)
    assert workflow[True] == {"pull_request": None}  # PyYAML reads the key `on` as True
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert job["if"] == "github.event.pull_request.head.repo.full_name == github.repository"

    for step in job["steps"]:
        if "uses" in step:  # an action is pinned to a full commit id
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"])
        if step.get("uses", "").startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False

    # Only the step that runs the test may read a secret.
    (test_step,) = [step for step in job["steps"] if step.get("run") == "uv run scrimmage test"]
    assert "secrets." in str(test_step.pop("env"))
    assert "secrets." not in str(workflow)


def test_three_pages_name_every_connection_scrimmage_makes() -> None:
    """test_docs_site.py checks that the sentences are the same on each page."""
    for text in ((ROOT / "README.md").read_text(), page("index.md"), page("security.md")):
        section = text.split("\n## Your data stays on your machine\n")[1].split("\n## ")[0]
        for fact in (
            "no telemetry",
            "three kinds of connection, and no others",
            "its own control server",
            "service address your `scrimmage.toml` names",
            "to GitHub when you run `scrimmage prices update`",
            "your IP address and the `User-Agent`",
            "`HTTPS_PROXY`",
            "No test run makes that connection",
        ):
            assert fact in section


def test_the_install_page_names_every_extra() -> None:
    project = tomllib.loads((PACKAGE / "pyproject.toml").read_text())["project"]
    for extra in project["optional-dependencies"]:
        assert f"`scrimmage[{extra}]`" in page("install.md")


def test_every_claim_that_a_call_is_refused_says_gated() -> None:
    """A call that Scrimmage does not gate runs for real."""
    allowed = set()
    for name in CLAIM_PAGES:
        for sentence in claim_sentences(name):
            if not any(word in sentence.lower() for word in CLAIM_WORDS):
                continue
            pieces = {piece for piece in NOT_A_GATED_CALL if piece in sentence}
            allowed |= pieces
            assert pieces or says_gated(sentence) or GATE_LINK.search(sentence), (name, sentence)
    assert allowed == NOT_A_GATED_CALL.keys(), "remove the entries that no page has now"


def test_the_first_use_of_gated_on_a_page_links_to_its_definition() -> None:
    for name in CLAIM_PAGES:
        if name != "docs/concepts/calls.md":  # it holds the definition
            uses = [s for s in claim_sentences(name) if says_gated(s) and not s.startswith("#")]
            assert not uses or GATE_LINK.search(uses[0]), (name, uses[0])


def test_no_page_calls_a_gated_client_reported() -> None:
    """These clients are gated. Only botocore and a request built by hand are just reported."""
    client = re.compile(r"urllib\.request|`http\.client`|aiohttp")
    reported = re.compile(r"\breported\b|ungated|only a notice|notice line")
    other = re.compile(r"not reported|built by hand|putrequest|xmlrpc")
    for path in DOCS.rglob("*.md"):
        if path.name != "changelog.md":  # it describes past releases
            for line in path.read_text().splitlines():
                wrong = client.search(line) and reported.search(line) and not other.search(line)
                assert not wrong, (path.name, line)
