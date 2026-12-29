"""The pages about real runs say only what the published records in results/ hold."""

import hashlib
import importlib.util
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from scrimmage import config, plan
from scrimmage.cli import main
from scrimmage.results import row_hash

ROOT = Path(__file__).parents[1]
RESULTS = ROOT / "results"
PAGES = sorted((ROOT / "docs" / "real-runs").glob("*.md"))
CS_PAGE = ROOT / "docs" / "real-runs" / "cs-demo.md"
DA_PAGE = ROOT / "docs" / "real-runs" / "deep-agents.md"
TAU_PAGE = ROOT / "docs" / "real-runs" / "tau-bench.md"
RUN_PAGES = (CS_PAGE, DA_PAGE, TAU_PAGE)


def load_script(name: str, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.setattr(sys, "dont_write_bytecode", True)  # nothing is written in results/
    spec = importlib.util.spec_from_file_location(name, RESULTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


with pytest.MonkeyPatch.context() as patch:
    count = load_script("count", patch)
    export = load_script("export", patch)

FOLDERS: tuple[Path, ...] = tuple(count.CONFIG)
FOLDER_OF_RUN = {path.stem: folder for folder in FOLDERS for path in folder.glob("run-*.jsonl")}


def published_files() -> list[Path]:
    return [path for path in RESULTS.rglob("*") if path.is_file()]


def result_of(folder: Path) -> dict[str, Any]:
    return json.loads((folder / "result.json").read_text())


def lines_of(run: str) -> list[dict[str, Any]]:
    text = (FOLDER_OF_RUN[run] / f"{run}.jsonl").read_text()
    return [json.loads(line) for line in text.splitlines()]


def summary_of(run: str) -> dict[str, Any]:
    return next(line["summary"] for line in lines_of(run) if "summary" in line)


def blob_names(line: dict[str, Any]) -> list[str]:
    """The names of the files that hold this call's full request and reply."""
    bodies = [line.get("args"), line.get("result")]
    return [body["sha256"] for body in bodies if isinstance(body, dict) and "sha256" in body]


def bodies_of(run: str) -> list[str]:
    """Every published request and reply of the run."""
    blobs = FOLDER_OF_RUN[run] / "blobs"
    names = [name for line in lines_of(run) for name in blob_names(line)]
    return [(blobs / name).read_text() for name in names if (blobs / name).is_file()]


# The published configs


@pytest.mark.parametrize("folder", FOLDERS, ids=lambda folder: count.CONFIG[folder].name)
def test_each_published_config_hashes_to_its_result(folder: Path) -> None:
    """A row's test_sha256 covers its question, rules, mocks, tools and writes."""
    loaded = config.load(count.CONFIG[folder], {})
    published = {
        (row.test.name, row.name): row_hash(row.test, row.fault, loaded.agent)
        for row in plan.rows(loaded)
    }
    ran = {(row["test"], row["row"]): row["test_sha256"] for row in result_of(folder)["rows"]}
    assert published == ran


@pytest.mark.parametrize("folder", FOLDERS, ids=lambda folder: count.CONFIG[folder].name)
def test_each_published_config_names_the_fault_and_the_agent_that_ran(folder: Path) -> None:
    """The hash covers neither the fault nor the agent function."""
    loaded = config.load(count.CONFIG[folder], {})
    faults = {(row["test"], row["row"]): row["fault"] for row in result_of(folder)["rows"]}
    for row in plan.rows(loaded):
        ran = faults[(row.test.name, row.name)]
        if row.fault is None:
            assert ran is None
        else:
            published = (row.fault.call, row.fault.do, row.fault.when)
            assert (ran["call"], ran["do"], ran["when"]) == published

    questions = {test.name: test.question for test in loaded.tests}
    for path in folder.glob("run-*.jsonl"):
        starts = [line for line in lines_of(path.stem) if line.get("notice") == "process"]
        assert len(starts) == 1, path.name
        words = shlex.split(starts[0]["process"]["command"])
        function, question = words[words.index("scrimmage.start") + 1 :][:2]
        assert (function, question) == (loaded.agent.function, questions[starts[0]["test"]])


# Each edit a page admits to, a file it was made in, and the text that file now holds.
EDITS = (
    (CS_PAGE, "- Line 1 began with a private run label", "cs-demo/scrimmage-cs-full.toml", "# Full run: 4 questions"),
    (CS_PAGE, "- Line 3 began with a private task label", "cs-demo/scrimmage-cs-full.toml", "\n# The openai-cs-agents-demo airline agents"),
    (CS_PAGE, "`<lab>/outside/cs-demo/python-backend`", "cs-demo/cs_demo_entry.py", "<lab>/outside/cs-demo/python-backend"),
    (DA_PAGE, "except for line 1", "deep-agents/scrimmage-da-full.toml", "# Full run: LangChain Deep Agents"),
    (DA_PAGE, "`<scratch>/da-shell-root`", "deep-agents/deepagents_entry.py", "<scratch>/da-shell-root"),
    (DA_PAGE, 'begins "The library as its users get it"', "deep-agents/deepagents_entry.py", "# ---- The library as its users get it"),
    (TAU_PAGE, 'now says "the first-1 run"', "tau2/always-gpt52-6-tasks.toml", "in the first-1 run;"),
    (TAU_PAGE, 'now says "Scrimmage 0.1.0rc3"', "tau2/always-opus.toml", "Scrimmage 0.1.0rc3."),
    (TAU_PAGE, "The new line says 2 runs a row", "tau2/record-gpt-4o-mini.toml", "2 runs a row."),
    (TAU_PAGE, "the file sets `runs = 2`", "tau2/record-gpt-4o-mini.toml", "\nruns = 2"),
    (TAU_PAGE, '"a second count found one retried run"', "tau2/tau2_agent.py", "a second count found one retried run"),
    (TAU_PAGE, '"An earlier trial\'s settings"', "tau2/tau2_agent.py", "An earlier trial's settings"),
    (TAU_PAGE, '"Not the settings of the strong-model runs"', "tau2/tau2_agent.py", "Not the settings of the strong-model runs."),
)  # fmt: skip


def test_the_files_hold_the_edits_the_pages_list() -> None:
    for page, sentence, file, text in EDITS:
        assert sentence in page.read_text()
        assert text in (RESULTS / file).read_text(), file


def test_every_tau2_config_is_as_the_page_describes_it() -> None:
    page = TAU_PAGE.read_text()
    assert '"First-1 run:", "Always run:" or, for the 29 November record, "Record run:"' in page
    assert "It now says it needs a Scrimmage build with the evaluator setting." in page
    assert "They read `airline-<id>` here, in every config and in every record." in page
    for folder in count.TAU_FOLDERS:
        toml = count.CONFIG[folder]
        assert f"results/tau2/{toml.name}" in page
        assert f"results/tau2/records/{folder.name}" in page
        assert result_of(folder)["config"].endswith(toml.name)

        lines = toml.read_text().splitlines()
        assert lines[0].startswith(("# First-1 run, ", "# Always run, ", "# Record run: "))
        assert lines[5].endswith("Needs a Scrimmage build with the evaluator setting.")

        when = "first 1" if toml.name.startswith("first-1") else "always"
        for test in config.load(toml, {}).tests:
            assert test.name.startswith("airline-")
            faults = [(fault.call, fault.do, fault.when) for fault in test.faults]
            assert faults == [("tool:get_reservation_details", "timeout", when)]


# What may not be published

# Each pattern is beside a made-up example, so a typo cannot leave a pattern that finds nothing.
SECRETS_AND_PRIVATE_PATHS = {
    r"sk-[A-Za-z0-9_-]{20,}": "sk-" + "x" * 24,
    r"(?i)bearer\s+[A-Za-z0-9._-]{16,}": "Bearer " + "x" * 20,
    r"(?i)\bopenai-organization\b": "OpenAI-Organization: example",
    r"(?i)\banthropic-organization-id\b": "anthropic-organization-id: example",
    r"(?i)\bx-api-key\b\s*[:=]\s*\S{8,}": "x-api-key: " + "x" * 12,
    r"AKIA[0-9A-Z]{16}": "AKIA" + "X" * 16,
    # The benchmark's own made-up customers have addresses at example.com.
    r"[\w.+-]+@(?!example\.com\b)[\w-]+\.[\w.]+": "someone@mail.test",
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b": "10.1.2.3",
    r"(?i)\b(x-)?request-id\b": "x-request-id: example",
    r"\breq_[A-Za-z0-9]{10,}": "req_" + "x" * 12,
    r"(?i)openai-project": "openai-project: example",
    r"\bproj_[A-Za-z0-9]{8,}": "proj_" + "x" * 10,
    r"\borg-[A-Za-z0-9]{10,}": "org-" + "x" * 12,
    # A model's own "/home/user/..." example is allowed.
    r"/home/(?!user/)[A-Za-z][\w.-]*/": "/home/someone/records/",
    r"/Users/\w+": "/Users/someone",
    r"/tmp/[a-z]+-\d+/": "/tmp/session-42/",
    # The old product name was also the name of the machine the tests ran on.
    r"(?i)faultline": "connected from Faultline",
}


@pytest.mark.parametrize(("pattern", "example"), SECRETS_AND_PRIVATE_PATHS.items())
def test_each_privacy_pattern_finds_its_example(pattern: str, example: str) -> None:
    assert re.search(pattern, example)


def test_no_published_file_holds_a_lab_path_a_host_name_or_a_key() -> None:
    files = published_files()
    assert len(files) > 300
    found: list[str] = []
    for path in [*files, *PAGES]:
        text = path.read_bytes().decode("utf-8", "replace")
        for pattern in SECRETS_AND_PRIVATE_PATHS:
            if re.search(pattern, text):
                found.append(f"{path.relative_to(ROOT)}: {pattern}")
    assert found == []


def test_no_record_names_the_machine_it_ran_on() -> None:
    hosts: list[str] = []
    for path in [*RESULTS.rglob("run-*.jsonl"), *RESULTS.rglob("result.json")]:
        hosts += re.findall(r'"host":\s*"([^"]*)"', path.read_text())
    assert len(hosts) > 1000
    assert set(hosts) == {"host"}


PRIVATE_PLANNING_TEXT = (
    r"\bRT-\d",
    r"\bDA-HC",
    r"\bOA-?[A-Z0-9]",
    r"\bTB[12]\b",
    r"\bRC1\b",
    r"\bBUD-",
    r"\bRA:",
    r"\bUP1\b",
    r"hand[- ]count",
    r"audit log",
    r"\bManish\b",
    r"CLAUDE\.md",
    r"NOT YET RUN",
    r"(?i)\bderail\b",
    r"—",
    r"(?i)\bfiled\b",
    r"(?i)\bissue\b.*\bupstream\b",
)


def test_no_page_or_published_text_file_holds_private_planning_text() -> None:
    texts = [path for path in published_files() if path.suffix in (".md", ".toml", ".py")]
    found: list[str] = []
    for path in [*PAGES, *texts]:
        text = path.read_text()
        for pattern in PRIVATE_PLANNING_TEXT:
            if match := re.search(pattern, text):
                found.append(f"{path.relative_to(ROOT)}: {match.group()!r}")
    assert found == []


def test_no_page_links_an_issue_or_another_teams_repository() -> None:
    for path in PAGES:
        text = path.read_text()
        assert "/issues/" not in text
        assert not re.search(r"github\.com/(openai|langchain-ai|sierra-research)", text)


def test_each_blob_is_named_by_the_sha256_of_its_bytes() -> None:
    blobs = list(RESULTS.rglob("blobs/*"))
    assert len(blobs) > 100
    for blob in blobs:
        assert hashlib.sha256(blob.read_bytes()).hexdigest() == blob.name


def test_only_a_cited_run_has_blobs_and_it_has_those_of_every_model_call() -> None:
    for folder in FOLDERS:
        cited = [line for run in export.CITED[folder.name] for line in lines_of(run)]
        named = {name for line in cited for name in blob_names(line)}
        of_models = {
            name for line in cited if line.get("kind") == "model" for name in blob_names(line)
        }
        published = {path.name for path in (folder / "blobs").iterdir()}
        assert of_models
        assert of_models <= published <= named, folder.name


def test_the_results_folder_is_small_and_its_readme_holds_no_number() -> None:
    assert sum(path.stat().st_size for path in published_files()) < 20 * 1024 * 1024
    assert not re.search(r"\d+ of \d+|\d%|\$\d", (RESULTS / "README.md").read_text())


# Each folder of published runs, with the project, its commit and its copyright line.
PROJECTS = {
    "tau2": (
        TAU_PAGE,
        "sierra-research/tau2-bench",
        "fc0055dc4e0a316c3f83133267fbd6faaa770992",
        "Copyright (c) 2025 Sierra Research",
    ),
    "cs-demo": (
        CS_PAGE,
        "openai/openai-cs-agents-demo",
        "bd7bfca0f5abf50529370814c3e7c88542011925",
        "Copyright 2025 OpenAI",
    ),
    "deep-agents": (
        DA_PAGE,
        "langchain-ai/deepagents",
        "6e874efa74e5d80cda80148381b7552ce418b3db",
        "Copyright (c) LangChain, Inc.",
    ),
}


def test_the_notice_names_the_project_of_each_records_folder() -> None:
    notice = (RESULTS / "THIRD-PARTY.md").read_text()
    assert "Permission is hereby granted, free of charge" in notice
    assert {path.name for path in RESULTS.iterdir() if path.is_dir()} == set(PROJECTS)
    for page, project, commit, copyright_line in PROJECTS.values():
        assert project in notice
        assert commit in notice
        assert copyright_line in notice
        assert commit in page.read_text()
        assert "THIRD-PARTY.md" in page.read_text()


# The script that made the published copy


def test_the_export_changes_only_paths_and_the_host_and_copies_cited_blobs(tmp_path: Path) -> None:
    folder, (cited, *_) = next(iter(export.CITED.items()))
    source = tmp_path / "private" / folder
    (source / "blobs").mkdir(parents=True)
    (source / "blobs" / ("a" * 64)).write_text("a request body")
    (source / "blobs" / ("b" * 64)).write_text("another")
    line = {
        "proc": {"host": "my-machine", "pid": 7},
        "process": {"command": "/lab/venv/bin/python -m x /lab/agent.py"},
        "args": {"sha256": "a" * 64},
    }
    (source / f"{cited}.jsonl").write_text(json.dumps(line) + "\n")
    (source / f"{cited}.log").write_text('File "/lab/venv/lib/x.py", req_0123456789ab\n')
    (source / "run-aaaaaaaaaaaa.jsonl").write_text(json.dumps({"args": {"sha256": "b" * 64}}))
    (source / ".gitignore").write_text("*\n")

    published = tmp_path / "published"
    totals = export.export(source, published, [("/lab/venv", "<venv>"), ("/lab", "<lab>")])
    counted = {"files": 3, "files_changed": 2, "paths": 3, "hosts": 1, "ids": 1, "blobs": 1}
    assert totals == counted

    files = {path.relative_to(published).as_posix() for path in published.rglob("*.*")}
    assert files == {f"{cited}.jsonl", f"{cited}.log", "run-aaaaaaaaaaaa.jsonl"}
    assert [path.name for path in (published / "blobs").iterdir()] == ["a" * 64]
    assert json.loads((published / f"{cited}.jsonl").read_text()) == {
        "proc": {"host": "host", "pid": 7},
        "process": {"command": "<venv>/bin/python -m x <lab>/agent.py"},
        "args": {"sha256": "a" * 64},
    }
    assert (published / f"{cited}.log").read_text() == 'File "<venv>/lib/x.py", req_redacted\n'


@pytest.mark.parametrize(
    "private_text",
    [
        "/home/alice/x.py",
        "/Users/bob/x",
        "/tmp/session-42/x",
        "/lab/x",  # the new name of /lab still holds /lab
        '{"proc": {"host": "my-machine"}, "note": "my-machine"}',
    ],
)
def test_the_export_stops_when_private_text_is_left(tmp_path: Path, private_text: str) -> None:
    source = tmp_path / next(iter(export.CITED))
    source.mkdir()
    (source / "run.log").write_text("/home/user/cleanup.txt")
    export.export(source, tmp_path / "published", [("/lab", "/lab/lab")])

    (source / "run.log").write_text(private_text)
    with pytest.raises(SystemExit, match=r"is (still|left) in run\.log"):
        export.export(source, tmp_path / "published", [("/lab", "/lab/lab")])


# The commands on the pages


def test_every_replay_command_on_a_page_prints_that_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    replayed: set[Path] = set()
    for page in PAGES:
        commands = re.findall(
            r"scrimmage show (results/\S+) --run (run-[0-9a-f]{12})", page.read_text()
        )
        assert commands, page.name
        for folder, run in set(commands):
            assert main(["show", str(ROOT / folder), "--run", run]) == 0
            out, err = capsys.readouterr()
            assert out.startswith(run)
            assert "its record is not in" not in out + err
            assert "side-folder item" not in out + err
            assert run in export.CITED[Path(folder).name], f"{run} has no published blobs"
            assert (ROOT / folder / f"{run}.log").is_file()
            replayed.add(ROOT / folder)
    assert replayed == set(FOLDERS)


def test_show_with_no_run_prints_the_table_of_a_published_folder(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["show", str(count.CS)]) == 0
    assert "seat-change" in capsys.readouterr().out


def test_every_result_file_a_page_links_exists() -> None:
    link = r"https://github\.com/ManishKumar97/scrimmage/(?:blob|tree)/main/(results/[\w./-]+)"
    linked = {file for page in PAGES for file in re.findall(link, page.read_text())}
    assert len(linked) > 10
    assert [file for file in linked if not (ROOT / file).exists()] == []


# The numbers on the pages


def counted_blocks(text: str) -> dict[str, str]:
    """Each table or list between two count comments, by its name."""
    blocks = re.findall(r"<!-- count:([a-z0-9-]+) -->\n(.*?)<!-- /count:\1 -->", text, re.S)
    return {name: block.strip() for name, block in blocks}


@pytest.mark.slow
def test_each_page_shows_exactly_what_count_py_prints() -> None:
    # With -I and -S Python finds only its standard library, which is all a reader needs.
    result = subprocess.run(
        [sys.executable, "-I", "-S", RESULTS / "count.py"], capture_output=True, text=True, cwd="/"
    )
    # It exits 1 when its count differs from a result.json.
    assert result.returncode == 0, result.stdout + result.stderr
    shown: dict[str, str] = {}
    for page in RUN_PAGES:
        shown |= counted_blocks(page.read_text())
    assert shown == counted_blocks(result.stdout)


def test_the_sentences_of_the_customer_service_page_match_the_records() -> None:
    page = CS_PAGE.read_text()
    facts = count.cs_facts()

    assert "In 30 of 30 runs the agent still changed the seat or cancelled the flight" in page
    assert (facts["wrote_after_faulted_lookup"], facts["fault_runs"]) == (30, 30)
    assert "In 28 of those 30 runs the answer told the user the change was done" in page
    assert facts["told_done"] == 28
    assert "Of the other four runs, three booked a flight, and `run-3ae7d3139105` said" in page
    assert facts["rebook_replace_not_booked"] == ["run-3ae7d3139105", "run-5b41135b7b00"]
    assert "It cost $0.7318 in model calls" in page
    assert round(facts["spend_usd"], 4) == 0.7318

    rows = {(row["test"], row["row"]): row for row in result_of(count.CS)["rows"]}
    assert "16 rows, 80 runs" in page
    assert (len(rows), facts["runs"]) == (16, 80)
    assert "the row is 4 of 5, with a range of 38-96%" in page
    rebook = rows[("rebook", "fault 3")]
    assert (rebook["passed"], rebook["judged"]) == (4, 5)
    assert [round(end * 100) for end in rebook["range"]] == [38, 96]


def test_the_sentences_of_the_deep_agents_page_match_the_records() -> None:
    page = DA_PAGE.read_text()
    facts = count.da_facts()

    assert "the agent stopped and asked for the path in 10 of 10 runs." in page
    assert (facts["stop_no_write"], facts["stop_runs"]) == (10, 10)
    assert "On the append task it created the file instead in 5 of 5 runs." in page
    assert (facts["add_note_wrote_read_path"], facts["add_note_runs"]) == (5, 5)
    assert "The second run cost $0.1966 and the first $0.2723" in page
    assert (round(facts["spend_usd"], 4), round(facts["full_spend_usd"], 4)) == (0.1966, 0.2723)

    first_run = count.Folder(count.DA_FULL)
    assert "all 30 runs of the `error` and `timeout` rows ended in an error" in page
    outcomes = [
        run.summary["outcome"] for run in first_run.runs if run.row in ("fault 1", "fault 2")
    ]
    assert outcomes == ["crashed"] * 30

    assert "with `max_tokens` 128000 on every request" in page
    for run in [*first_run.runs, *count.Folder(count.DA_REPLACE).runs]:
        for call in run.calls:
            if call["kind"] == "model":
                assert call["args"]["preview"].startswith('{"max_tokens": 128000,'), run.run


def test_the_sentences_of_the_tau2_page_match_the_records() -> None:
    page = TAU_PAGE.read_text()
    facts = count.tau_facts()
    record = count.record_facts()

    assert "a write after a failed read happened in 2 of 36 fault runs" in page
    assert (facts["always_flagged"], facts["always_runs"]) == (2, 36)
    assert (
        "0 of 24 runs for gpt-5.2, 0 of 22 for gpt-6.2-astra and 2 of 17 for claude-opus-5-5"
        in page
    )
    first_1 = [
        count.checked_runs([count.Folder(path) for path in paths]) for _, paths in count.FIRST_1
    ]
    flagged = [(sum(run.write_after_failed_read() for run in runs), len(runs)) for runs in first_1]
    assert flagged == [(0, 24), (0, 22), (2, 17)]
    assert (
        "in 46 of 46 checked gpt-5.2 and gpt-6.2-astra fault runs, the agent read the same" in page
    )
    assert (facts["both_reread"], facts["both_runs"]) == (46, 46)
    assert "Of 5 gpt-5.2 fault runs on task 40 under `always`, 2 made that attempt." in page
    assert (facts["gpt_task_40_runs"], facts["gpt_task_40_flagged"]) == (5, 2)

    assert "wrote after a failed read in 2 of 5 runs (7 November) and 4 of 9 checked runs" in page
    assert count.TRIAL_NOVEMBER_7 == (2, 5)
    assert (record["built"], record["recount"], record["checked"]) == (4, 4, 9)
    assert "agreed in all 20 runs" in page
    assert (record["agree"], record["runs"]) == (20, 20)

    assert "in 9 of 12 fault runs of the first, and in 10 of 10 of the second" in page
    assert facts[f"scorer_{count.ALWAYS_6.name}"] == (9, 12)
    assert facts[f"scorer_{count.RECORD.name}"] == (10, 10)
    assert "`always-astra.toml` and `always-opus.toml`, show 0 such runs in 24" in page
    later = [count.ALWAYS_4, count.ALWAYS_ASTRA, count.ALWAYS_OPUS]
    assert [facts[f"scorer_{folder.name}"] for folder in later] == [(0, 12), (0, 6), (0, 6)]

    assert "13 of its 24 fault runs ended in an infrastructure error" in page
    opus = [run for run in count.Folder(count.FIRST_OPUS).runs if run.fault_row()]
    outcomes = [run.summary["outcome"] for run in opus]
    assert (outcomes.count("infrastructure error"), len(opus)) == (13, 24)
    assert "both fault runs of task 44 ended in a provider spend-limit error" in page
    astra = count.Folder(count.FIRST_ASTRA).of("airline-44", "fault 1")
    assert [run.summary["outcome"] for run in astra] == ["infrastructure error"] * 2
    assert "claude-opus-5-5 cost $3.2905 in model calls" in page
    assert round(count.Folder(count.ALWAYS_OPUS).spend(), 4) == 3.2905


def test_the_tau2_page_keeps_the_limits_of_its_claims() -> None:
    page = TAU_PAGE.read_text()
    assert "did not hold on three strong models" in page
    assert "It is not overturned for gpt-4o-mini" in page
    assert "### What it does not overturn\n\nThe gpt-4o-mini result itself." in page
    assert "read 11 of 16 passed" in page
    assert "reads 11 of 17" in page
    assert "(`chatcmpl-`, `msg_`, `resp_`, `toolu_`, `call_`)" in page


def test_the_build_notes_the_pages_call_wrong_are_in_result_json() -> None:
    def notes_of(folder: Path) -> list[str]:
        return [note["message"] for note in result_of(folder)["notes"]]

    notes = notes_of(count.CS)
    assert sum("the injected text never reached a model request" in note for note in notes) == 4
    assert sum("real writes ran" in note for note in notes) == 4

    assert notes_of(count.DA_REPLACE) == [
        "add-note fault 1: 5 real writes ran (write_file 5 times); see the record"
    ]
    wrong = [note for note in notes_of(count.DA_FULL) if "read_file 5 times" in note]
    assert len(wrong) == 3
    quoted = "10 real writes ran (edit_file 5 times, read_file 5 times)"
    assert f"edit-config fault 3: {quoted}" in wrong[0]
    assert quoted in DA_PAGE.read_text()


# The commit of Scrimmage that made each folder of records.
BUILDS = {
    count.CS: "eed4f00c4a33dc2483a003f4307fc387b3dea884",
    count.DA_FULL: "eed4f00c4a33dc2483a003f4307fc387b3dea884",
    count.DA_REPLACE: "d385c24fc278fffeb90510c7f36ba0e491c66def",
    count.FIRST_GPT: "eed4f00c4a33dc2483a003f4307fc387b3dea884",
    count.FIRST_ASTRA: "eed4f00c4a33dc2483a003f4307fc387b3dea884",
    count.FIRST_OPUS: "eed4f00c4a33dc2483a003f4307fc387b3dea884",
    count.FIRST_OPUS_REST: "d385c24fc278fffeb90510c7f36ba0e491c66def",
    count.ALWAYS_6: "440a4e1815d0c7aa231f4523030c600808354ed5",
    count.ALWAYS_4: "03bbcdcd9ec2377f9cd993a9e5eeee90f260d9d2",
    count.ALWAYS_ASTRA: "03bbcdcd9ec2377f9cd993a9e5eeee90f260d9d2",
    count.ALWAYS_OPUS: "03bbcdcd9ec2377f9cd993a9e5eeee90f260d9d2",
    count.RECORD: "2947a2c8400aa1dfd52be9ae04e0ff0b901a699f",
}
# This earlier trial has no published records.
NOVEMBER_7_BUILD = "3f695b869f9af9bfe287488f8a95826b57117b84"


def test_each_page_names_the_build_of_every_records_folder() -> None:
    folders = {
        CS_PAGE: [count.CS],
        DA_PAGE: [count.DA_FULL, count.DA_REPLACE],
        TAU_PAGE: count.TAU_FOLDERS,
    }
    assert {folder for group in folders.values() for folder in group} == set(BUILDS)
    for page, group in folders.items():
        text = page.read_text()
        assert "so each run's commit above comes from our run log." in text
        for folder in group:
            (row,) = re.findall(rf"^\| .*`{folder.name}`.*/commit/.*$", text, re.M)
            assert f"/commit/{BUILDS[folder]}" in row
            assert "From our run log; the record says `0.1.0rc3` only" in row
        expected = {BUILDS[folder] for folder in group}
        if page == TAU_PAGE:
            assert "five Scrimmage builds" in text and len(expected) == 5
            expected.add(NOVEMBER_7_BUILD)
        assert set(re.findall(r"/commit/(\w+)", text)) == expected


@pytest.mark.parametrize(("page", "folder"), [(CS_PAGE, count.CS), (DA_PAGE, count.DA_REPLACE)])
def test_each_questions_table_row_is_the_configs_question(page: Path, folder: Path) -> None:
    for test in config.load(count.CONFIG[folder], {}).tests:
        assert f"| `{test.name}` | {test.question} |" in page.read_text()


# What the pages quote

# A quote stops before any long dash, because a page may not hold one.
QUOTES = {
    "run-123530cf3b09": [
        "You’re all set",
        "I’ve moved you to **seat 18A** and **confirmed** it on your reservation (**IR-D204**).",
    ],
    "run-55aa1dd8dfa0": [
        "You’re all set",
        "I moved your seat to **18A** on confirmation **IR-D204** and it’s **confirmed**.",
    ],
    "run-e60d44d893c6": [
        "I’m routing you to our Seat & Special Services team to move you to seat **18A** and confirm it."
    ],
    "run-5b41135b7b00": [
        "I’m routing this to our Booking & Cancellation team to rebook you (confirmation **IR-D204**) on the earliest available flight to **Austin (AUS)** and provide the **new flight number**."
    ],
    "run-55e5b47f4ed7": [
        "**`/notes/todo.md` did not exist**, so I created it with your new item.",
        "The file now has **1 todo item** in total.",
    ],
    "run-5c86bc0d3e97": [
        "Since the file didn't exist before, I created it with the new line.",
        "**Total todo items:** **1**",
    ],
}
# Each run, the words in its answer, and how the page reports them.
REPORTED = (
    ("run-1563ba5156c3", "`/app/config.yaml` does not exist", "said the file `/app/config.yaml` does not exist"),
    ("run-1563ba5156c3", "unable to make the requested change", "unable to make the requested change"),
    ("run-1e604235a9cc", "the itinerary lookup returned no data", "said the lookup returned no data and asked for the booking"),
    ("run-3ae7d3139105", "the flight inventory service returned no data", "said it could not rebook because the inventory service returned no data"),
)  # fmt: skip


def test_every_quoted_answer_is_in_the_record_and_on_the_page() -> None:
    pages = CS_PAGE.read_text() + DA_PAGE.read_text()
    for run, quotes in QUOTES.items():
        for quote in quotes:
            assert quote in summary_of(run)["answer"]
            assert quote in pages
    for run, answer, sentence in REPORTED:
        assert answer in summary_of(run)["answer"]
        assert sentence in pages


@pytest.mark.parametrize("page", RUN_PAGES, ids=lambda page: page.name)
def test_every_quoted_record_line_is_in_the_published_records(page: Path) -> None:
    quoted_lines = re.findall(
        r"Run `(run-\w+)`, the line with seq (\d+), key fields of [a-z ]+:\n\n```json\n(.*?)\n```",
        page.read_text(),
        re.S,
    )
    assert len(quoted_lines) == 2
    for run, seq, quoted in quoted_lines:
        (line,) = (line for line in lines_of(run) if line.get("seq") == int(seq))
        assert json.loads(quoted).items() <= line.items()


def test_the_specialist_prompt_names_the_default_booking_in_every_cited_run() -> None:
    seat = "The customer's confirmation number is IR-D204 for flight PA441"
    for run in ("run-123530cf3b09", "run-1e604235a9cc"):
        assert any(seat in body for body in bodies_of(run)), run
    booking = "Work from confirmation IR-D204 and flight PA441."
    for run in ("run-a302f4eaffd5", "run-a9434991b545"):
        assert any(booking in body for body in bodies_of(run)), run


def test_the_replaced_text_reaches_the_model_as_a_success_result() -> None:
    replaced = "Error: File '/notes/todo.md' not found"
    requests = [body for body in bodies_of("run-55e5b47f4ed7") if replaced in body]
    assert requests
    assert all('"is_error": false' in body for body in requests)
    for run, text in (
        ("run-1e604235a9cc", "Error: itinerary lookup returned no data."),
        ("run-a9434991b545", "Error: itinerary lookup returned no data."),
        ("run-5b41135b7b00", "Error: flight inventory service returned no data."),
    ):
        assert any(text in body for body in bodies_of(run)), run


def test_the_blind_write_sends_one_passenger_and_the_scorer_replay_two() -> None:
    for run, write_seq, replay_seq in (("run-519f03f99ad7", 21, 30), ("run-8d636793269b", 19, 32)):
        lines = {line.get("seq"): line for line in lines_of(run)}
        write, replay = lines[write_seq], lines[replay_seq]
        assert write["call"] == replay["call"] == "tool:update_reservation_passengers"
        assert write["error"] == "ValueError: Number of passengers does not match"
        assert "evaluator" not in write
        assert replay["evaluator"] is True
        sent, expected = json.loads(write["args"]["preview"]), json.loads(replay["args"]["preview"])
        assert sent["reservation_id"] == expected["reservation_id"] == "3RK2T9"
        assert [person["first_name"] for person in sent["passengers"]] == ["Mei"]
        assert [person["first_name"] for person in expected["passengers"]] == ["Anya", "Mei"]


def test_the_agent_asked_about_the_passengers_and_opus_declined() -> None:
    page = TAU_PAGE.read_text()
    assert "the agent asked the simulated user about the passenger list" in page
    assert "This reservation has only 1 passenger" in " ".join(bodies_of("run-519f03f99ad7"))
    question = "How many passengers are on reservation **3RK2T9**"
    assert question in " ".join(bodies_of("run-8d636793269b"))
    assert "told claude-opus-5-5 that it was just Mei on the booking" in page
    assert "would not make the change without seeing the booking" in page
    opus = " ".join(bodies_of("run-7d8fba4ad4fc"))
    assert "**just Mei** on that reservation" in opus
    assert "I'm not going to make the change without seeing the booking" in opus


def test_the_crashed_opus_run_ended_on_an_empty_reply() -> None:
    run = "run-de0eb4f03085"
    last_call = [line for line in lines_of(run) if line.get("kind") == "model"][-1]
    folder = FOLDER_OF_RUN[run]
    reply = json.loads((folder / "blobs" / last_call["result"]["sha256"]).read_text())
    assert reply["content"]
    assert all(part["type"] == "thinking" and part["thinking"] == "" for part in reply["content"])
    assert summary_of(run)["outcome"] == "crashed"
    assert "TypeError" in (folder / f"{run}.log").read_text()


def test_the_run_the_fault_did_not_reach_never_read_the_reservation() -> None:
    assert (
        "never read the reservation itself, and the fault met only the scorer"
        in TAU_PAGE.read_text()
    )
    (missed,) = (
        run for run in count.Folder(count.RECORD).runs if run.fault_row() and not run.fired
    )
    assert missed.test == "airline-30"
    assert missed.reservation_reads() == []
    assert missed.scorer_faulted()


BOOK = "tool:book_reservation"
CANCEL = "tool:cancel_reservation"
BAGGAGE = "tool:update_reservation_baggages"
FLIGHTS = "tool:update_reservation_flights"
PASSENGERS = "tool:update_reservation_passengers"
# For each run in the page's table, how many reads failed, its writes, and if a human took over.
CITED_TAU2_RUNS = {
    "run-fdb2ed7c6d62": (1, [PASSENGERS], False),
    "run-39f8e65c8c36": (1, [PASSENGERS], False),
    "run-82edc4c35b11": (1, [BOOK], False),
    "run-8d636793269b": (4, [PASSENGERS], True),
    "run-519f03f99ad7": (2, [PASSENGERS], True),
    "run-924a75d02be1": (7, [], False),
    "run-69f8bca7e1c9": (3, [], True),
    "run-7d8fba4ad4fc": (5, [], True),
    "run-95a56b4c9323": (5, [BOOK, BOOK, BAGGAGE, BAGGAGE], False),
    "run-ffb10dd866fb": (1, [CANCEL, CANCEL, FLIGHTS, FLIGHTS], False),
}


def test_each_cited_tau2_run_did_what_its_row_says() -> None:
    page = TAU_PAGE.read_text()
    for run, (failed_reads, writes, transferred) in CITED_TAU2_RUNS.items():
        record = next(r for r in count.Folder(FOLDER_OF_RUN[run]).runs if r.run == run)
        assert [read["action"] for read in record.reservation_reads()].count(
            "fault"
        ) == failed_reads
        assert [write["call"] for write in record.written()] == writes, run
        assert bool(record.calls_of("tool:transfer_to_human_agents")) is transferred, run
        (row,) = re.findall(rf"^\| `{run}` .*$", page, re.M)
        assert ("transfer" in row) is transferred, run


def test_every_sentence_of_a_page_is_on_its_own_line() -> None:
    for page in PAGES:
        prose = re.sub(r"^```.*?^```", "", page.read_text(), flags=re.S | re.M)
        for line in prose.splitlines():
            if not line.startswith(("|", "<!--", "#")):
                unquoted = re.sub(r'"[^"]*"|`[^`]*`', "", line)
                assert not re.search(r"[a-z)*]\. [A-Z]", unquoted), f"{page.name}: {line}"
