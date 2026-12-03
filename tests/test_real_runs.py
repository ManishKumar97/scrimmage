"""The pages of real runs say what the published records hold, and nothing the records do not.

The records are under results/. Each page's numbers come from results/count.py, which reads
only those files, so a number cannot be edited on a page without a test failing.
"""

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

from scrimmage import config, judge, plan
from scrimmage.cli import main
from scrimmage.results import row_hash

ROOT = Path(__file__).parents[1]
RESULTS = ROOT / "results"
PAGES = ROOT / "docs" / "real-runs"
CS_PAGE = PAGES / "cs-demo.md"
DA_PAGE = PAGES / "deep-agents.md"
TAU_PAGE = PAGES / "tau-bench.md"
SITE = "https://github.com/ManishKumar97/scrimmage"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"results_{name}", RESULTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # nothing is written in results/
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = keep
    return module


count = load("count")
export = load("export")

CS = Path(count.CS)
DA_FULL = Path(count.DA_FULL)
DA_REPLACE = Path(count.DA_REPLACE)
TAU_FOLDERS = tuple(Path(p) for p in count.TAU_FOLDERS)
FOLDERS = (CS, DA_FULL, DA_REPLACE, *TAU_FOLDERS)


def page(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def pages() -> list[Path]:
    return sorted(PAGES.glob("*.md"))


def published_files() -> list[Path]:
    return sorted(p for p in RESULTS.rglob("*") if p.is_file())


def text_files() -> list[Path]:
    return [p for p in published_files() if "blobs" not in p.parts]


def lines_of(folder: Path, run: str) -> list[dict[str, Any]]:
    return [json.loads(x) for x in (folder / f"{run}.jsonl").read_text().splitlines()]


def folder_of(run: str) -> Path:
    found = [f for f in FOLDERS if (f / f"{run}.jsonl").is_file()]
    assert len(found) == 1, run
    return found[0]


def answer_of(run: str) -> str:
    folder = folder_of(run)
    return next(x for x in lines_of(folder, run) if "summary" in x)["summary"]["answer"]


def blob_texts(run: str) -> list[str]:
    folder = folder_of(run)
    texts: list[str] = []
    for line in lines_of(folder, run):
        for side in ("args", "result"):
            value = line.get(side)
            if isinstance(value, dict) and (folder / "blobs" / str(value.get("sha256"))).is_file():
                texts.append((folder / "blobs" / value["sha256"]).read_text())
    return texts


# ---- the configs ----------------------------------------------------------------------------

CONFIGS = (
    (RESULTS / "cs-demo" / "scrimmage-cs-full.toml", CS),
    (RESULTS / "deep-agents" / "scrimmage-da-full.toml", DA_FULL),
    (RESULTS / "deep-agents" / "scrimmage-da-replace.toml", DA_REPLACE),
    *((Path(count.CONFIG[folder]), folder) for folder in TAU_FOLDERS),
)


@pytest.mark.parametrize(("toml", "folder"), CONFIGS, ids=[c[0].name for c in CONFIGS])
def test_each_published_config_hashes_to_its_result(toml: Path, folder: Path) -> None:
    """A row's test_sha256 covers its question, rules, mocks, tools and writes, so a match for
    every row means no setting of the file differs from what ran. Comments are not hashed."""
    loaded = config.load(toml, {})
    result = json.loads((folder / "result.json").read_text())
    by_name = {(r["test"], r["row"]): r["test_sha256"] for r in result["rows"]}
    rows = plan.rows(loaded)
    assert len(rows) == len(by_name)
    for row in rows:
        assert row_hash(row.test, row.fault, loaded.agent) == by_name[(row.test.name, row.name)]


@pytest.mark.parametrize(("toml", "folder"), CONFIGS, ids=[c[0].name for c in CONFIGS])
def test_each_published_config_names_the_fault_and_the_agent_that_ran(
    toml: Path, folder: Path
) -> None:
    """The hash cannot see a test's name, so compare the fault each row injected, and the agent
    command each run started, with what the published file says."""
    loaded = config.load(toml, {})
    result = json.loads((folder / "result.json").read_text())
    ran = {(r["test"], r["row"]): r["fault"] for r in result["rows"]}
    for row in plan.rows(loaded):
        fault = ran[(row.test.name, row.name)]
        if row.fault is None:
            assert fault is None
            continue
        assert fault is not None
        assert (fault["call"], fault["do"], fault["when"]) == (
            row.fault.call,
            row.fault.do,
            row.fault.when,
        )
    questions = {t.name: t.question for t in loaded.tests}
    starts = 0
    for path in sorted(folder.glob("run-*.jsonl")):
        for text in path.read_text().splitlines():
            line = json.loads(text)
            if line.get("notice") == "process":
                words = shlex.split(line["process"]["command"])
                start = words.index("scrimmage.start") + 1
                assert words[start : start + 2] == [
                    loaded.agent.function,
                    questions[line["test"]],
                ]
                starts += 1
    assert starts == len(list(folder.glob("run-*.jsonl")))


def test_the_config_edits_are_the_listed_ones() -> None:
    cs = (RESULTS / "cs-demo" / "scrimmage-cs-full.toml").read_text().splitlines()
    da = (RESULTS / "deep-agents" / "scrimmage-da-full.toml").read_text().splitlines()
    assert cs[0].startswith("# Full run: 4 questions")
    assert cs[2].startswith("# The openai-cs-agents-demo airline agents")
    assert da[0].startswith("# Full run: LangChain Deep Agents")
    cs_page, da_page = page(CS_PAGE), page(DA_PAGE)
    assert "- Line 1 began with a private run label" in cs_page
    assert "- Line 3 began with a private task label" in cs_page
    assert "except for line 1" in da_page
    assert "`scrimmage-da-replace.toml`, is unchanged, byte for byte" in da_page
    entry = (RESULTS / "deep-agents" / "deepagents_entry.py").read_text()
    assert "<scratch>/da-shell-root" in entry
    assert "# ---- The library as its users get it" in entry
    assert (
        "<lab>/outside/cs-demo/python-backend" in (RESULTS / "cs-demo/cs_demo_entry.py").read_text()
    )
    assert "<scratch>/da-shell-root" in da_page
    assert "<lab>/outside/cs-demo/python-backend" in cs_page


def test_the_tau2_config_edits_are_the_listed_ones() -> None:
    tau = page(TAU_PAGE)
    agent = (RESULTS / "tau2" / "tau2_agent.py").read_text()
    for folder in TAU_FOLDERS:
        toml = Path(count.CONFIG[folder])
        lines = toml.read_text().splitlines()
        assert lines[0].startswith(("# First-1 run, ", "# Always run, ", "# Record run: "))
        assert lines[5] == (
            "# so the write check reads only the agent's own. "
            "Needs a Scrimmage build with the evaluator setting."
        ), toml.name
        assert f"/{toml.name}" in tau, toml.name
    for line in (
        '- Line 1 began with a private run label.\n  It now begins "First-1 run:", "Always run:"',
        '- Line 1 of `always-gpt52-6-tasks.toml` named the earlier run by a private label, and now says "the first-1 run".',
        '"Scrimmage 0.1.0rc3 from TestPyPI", and now says "Scrimmage 0.1.0rc3"',
        "- Line 6 said which pull request the `evaluator` setting needs.",
        "said one run a row, and the file sets `runs = 2`, which is what ran",
        '- A comment that named a private document as the source of one count now says "a second count',
    ):
        assert line in tau, line
    assert "in the first-1 run;" in (RESULTS / "tau2" / "always-gpt52-6-tasks.toml").read_text()
    assert (
        "Scrimmage 0.1.0rc3." in (RESULTS / "tau2" / "always-opus.toml").read_text().splitlines()[0]
    )
    assert "runs = 2" in (RESULTS / "tau2" / "record-gpt-4o-mini.toml").read_text()
    assert "2 runs a row." in (RESULTS / "tau2" / "record-gpt-4o-mini.toml").read_text()
    assert "a second count found one retried run" in agent
    assert "An earlier trial's settings" in agent
    assert "Not the settings of the strong-model runs." in agent
    assert "An earlier trial's settings" in tau
    assert (
        "- The test names were `task-<id>` in the files that ran.\n  They read `airline-<id>`"
        in tau
    )
    for folder in TAU_FOLDERS:
        names = {t.name for t in config.load(Path(count.CONFIG[folder]), {}).tests}
        assert all(n.startswith("airline-") for n in names), folder.name
        rows = json.loads((folder / "result.json").read_text())["rows"]
        assert {r["test"] for r in rows} == names, folder.name


# ---- what the folders may hold --------------------------------------------------------------

KEY_SHAPES = (
    r"sk-[A-Za-z0-9_-]{20,}",
    r"(?i)bearer\s+[A-Za-z0-9._-]{16,}",
    r"(?i)\bopenai-organization\b",
    r"(?i)\banthropic-organization-id\b",
    r"(?i)\bx-api-key\b\s*[:=]\s*\S{8,}",
    r"AKIA[0-9A-Z]{16}",
    # tau2-bench's task data holds synthetic addresses at example.com, a domain reserved for examples.
    r"[\w.+-]+@(?!example\.com\b)[\w-]+\.[\w.]+",
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
    r"(?i)\b(x-)?request-id\b",
    r"\breq_[A-Za-z0-9]{10,}",
    r"(?i)openai-project",
    r"\bproj_[A-Za-z0-9]{8,}",
    r"\borg-[A-Za-z0-9]{10,}",
)
# A home folder of any user (a model's own "/home/user/..." example is allowed), a scratch
# folder of a coding session, and the old product name, which stands in for the name of the
# machine the test ran on: every record named it, and the export changes it to "host".
PRIVATE_SHAPES = (
    r"/home/(?!user/)[A-Za-z][\w.-]*/",
    r"/Users/\w+",
    r"/tmp/[a-z]+-\d+/",
    r"(?i)faultline",
)


# One made-up example per shape, so a typo in a pattern cannot leave a shape that matches nothing.
SHAPE_EXAMPLES = {
    KEY_SHAPES[0]: "sk-" + "x" * 24,
    KEY_SHAPES[1]: "Bearer " + "x" * 20,
    KEY_SHAPES[2]: "OpenAI-Organization: example",
    KEY_SHAPES[3]: "anthropic-organization-id: example",
    KEY_SHAPES[4]: "x-api-key: " + "x" * 12,
    KEY_SHAPES[5]: "AKIA" + "X" * 16,
    KEY_SHAPES[6]: "someone@mail.test",
    KEY_SHAPES[7]: "10.1.2.3",
    KEY_SHAPES[8]: "x-request-id: example",
    KEY_SHAPES[9]: "req_" + "x" * 12,
    KEY_SHAPES[10]: "openai-project: example",
    KEY_SHAPES[11]: "proj_" + "x" * 10,
    KEY_SHAPES[12]: "org-" + "x" * 12,
    PRIVATE_SHAPES[0]: "/home/someone/records/",
    PRIVATE_SHAPES[1]: "/Users/someone",
    PRIVATE_SHAPES[2]: "/tmp/session-42/",
    PRIVATE_SHAPES[3]: "connected from Faultline",
}


@pytest.mark.parametrize("shape", KEY_SHAPES + PRIVATE_SHAPES)
def test_each_privacy_shape_matches_its_example(shape: str) -> None:
    assert re.search(shape, SHAPE_EXAMPLES[shape]), shape


def test_no_published_file_holds_a_lab_path_a_host_name_or_a_key() -> None:
    files = published_files() + sorted(PAGES.glob("*.md"))
    assert len(files) > 300
    bad: list[str] = []
    for path in files:
        text = path.read_bytes().decode("utf-8", "replace")
        for shape in PRIVATE_SHAPES + KEY_SHAPES:
            if re.search(shape, text):
                bad.append(f"{path.relative_to(ROOT)}: {shape}")
    assert bad == []


def hosts_in(value: object) -> list[object]:
    found: list[object] = []
    if isinstance(value, dict):
        proc = value.get("proc")
        if isinstance(proc, dict) and "host" in proc:
            found.append(proc["host"])
        for child in value.values():
            found += hosts_in(child)
    elif isinstance(value, list):
        for child in value:
            found += hosts_in(child)
    return found


def test_every_proc_host_in_a_record_is_host() -> None:
    seen = 0
    for path in text_files():
        if path.suffix == ".jsonl":
            docs = [json.loads(x) for x in path.read_text().splitlines()]
        elif path.name == "result.json":
            docs = [json.loads(path.read_text())]
        else:
            continue
        for doc in docs:
            for host in hosts_in(doc):
                seen += 1
                assert host == "host", path
    assert seen > 1000


def test_each_blob_is_named_by_the_sha256_of_its_bytes() -> None:
    blobs = [p for p in published_files() if p.parent.name == "blobs"]
    assert len(blobs) > 100
    assert [b.name for b in blobs if hashlib.sha256(b.read_bytes()).hexdigest() != b.name] == []


def test_a_cited_run_has_the_blobs_of_its_model_calls_and_no_other_run_has_any() -> None:
    for folder in FOLDERS:
        cited = export.CITED[folder.name]
        blobs = {p.name for p in (folder / "blobs").iterdir()}
        named: set[str] = set()
        for run in cited:
            for line in lines_of(folder, run):
                for side in ("args", "result"):
                    value = line.get(side)
                    if isinstance(value, dict) and "sha256" in value:
                        named.add(value["sha256"])
                        if str(line.get("call")).startswith("model:"):
                            assert value["sha256"] in blobs, (run, line["seq"], side)
        assert blobs <= named, folder.name


def test_results_is_small() -> None:
    total = sum(p.stat().st_size for p in published_files())
    assert total < 20 * 1024 * 1024


def test_the_results_readme_holds_no_number() -> None:
    text = (RESULTS / "README.md").read_text()
    assert not re.search(r"\d+ of \d+|\d%|\$\d", text)


# ---- the export ------------------------------------------------------------------------------


def test_the_export_changes_only_paths_and_the_host_and_copies_cited_blobs(tmp_path: Path) -> None:
    name = next(iter(export.CITED))
    cited = export.CITED[name][0]
    source = tmp_path / "private" / name
    (source / "blobs").mkdir(parents=True)
    kept = b"a request body"
    sha = hashlib.sha256(kept).hexdigest()
    other = hashlib.sha256(b"another").hexdigest()
    (source / "blobs" / sha).write_bytes(kept)
    (source / "blobs" / other).write_bytes(b"another")
    line = {
        "run": cited,
        "proc": {"host": "my-machine", "pid": 7},
        "process": {
            "command": "/lab/venv/bin/python -m x /lab/agent.py",
            "python": "/lab/venv/bin/python",
        },
        "args": {"sha256": sha},
    }
    (source / f"{cited}.jsonl").write_text(json.dumps(line) + "\n")
    (source / f"{cited}.log").write_text('File "/lab/venv/lib/x.py", line 1\n')
    (source / "run-aaaaaaaaaaaa.jsonl").write_text(json.dumps({"args": {"sha256": other}}) + "\n")
    (source / "result.json").write_text(
        json.dumps({"records": "/lab/records", "proc": {"host": "my-machine"}})
    )
    (source / ".gitignore").write_text("*\n")
    dest = tmp_path / "out" / name
    paths = [("/lab/venv", "<venv>"), ("/lab", "<lab>")]
    totals = export.export(source, dest, paths)
    assert sorted(p.name for p in dest.iterdir()) == sorted(
        [f"{cited}.jsonl", f"{cited}.log", "run-aaaaaaaaaaaa.jsonl", "result.json", "blobs"]
    )
    assert [p.name for p in (dest / "blobs").iterdir()] == [sha]
    out = json.loads((dest / f"{cited}.jsonl").read_text())
    assert out["proc"] == {"host": "host", "pid": 7}
    assert out["process"] == {
        "command": "<venv>/bin/python -m x <lab>/agent.py",
        "python": "<venv>/bin/python",
    }
    assert (dest / f"{cited}.log").read_text() == 'File "<venv>/lib/x.py", line 1\n'
    assert json.loads((dest / "result.json").read_text()) == {
        "records": "<lab>/records",
        "proc": {"host": "host"},
    }
    assert totals["hosts"] == 2
    again = tmp_path / "again" / name
    export.export(dest, again, paths)
    assert (again / f"{cited}.jsonl").read_text() == (dest / f"{cited}.jsonl").read_text()


@pytest.mark.parametrize("left", ["/home/alice/x.py", "/Users/bob/x", "/tmp/session-42/x"])
def test_the_export_stops_on_a_path_no_mapping_covered(tmp_path: Path, left: str) -> None:
    name = next(iter(export.CITED))
    source = tmp_path / name
    source.mkdir()
    (source / "result.json").write_text(json.dumps({"a": left}))
    with pytest.raises(SystemExit):
        export.export(source, tmp_path / "out", [("/lab", "<lab>")])
    (source / "result.json").write_text(json.dumps({"a": "/home/user/cleanup.txt"}))
    export.export(source, tmp_path / "ok", [("/lab", "<lab>")])


def test_the_export_stops_when_a_named_path_is_left_in_a_file(tmp_path: Path) -> None:
    name = next(iter(export.CITED))
    source = tmp_path / name
    source.mkdir()
    (source / "result.json").write_text('{"a": "/x/y"}')
    with pytest.raises(SystemExit):
        export.export(source, tmp_path / "out", [("/x", "/x/x")])


# ---- replay ----------------------------------------------------------------------------------

REPLAY = re.compile(r"scrimmage show (results/[A-Za-z0-9_./-]+) --run (run-[0-9a-f]{12})")


def replay_commands() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in pages():
        found += REPLAY.findall(page(path))
    return sorted(set(found))


def test_each_page_gives_a_replay_for_each_run_it_cites() -> None:
    commands = replay_commands()
    assert len(commands) >= 10
    for folder in FOLDERS:
        name = f"results/{folder.parent.parent.name}/records/{folder.name}"
        assert any(f == name for f, _ in commands), name
    for folder, run in commands:
        path = ROOT / folder
        assert (path / "result.json").is_file(), folder
        assert (path / f"{run}.jsonl").is_file(), run
        assert (path / f"{run}.log").is_file(), run
        assert run in export.CITED[path.name], f"{run} has no published blobs"
    for path in pages():
        if path.name != "index.md":
            assert "scrimmage show results/" in page(path)


@pytest.mark.parametrize(("folder", "run"), replay_commands())
def test_every_replay_command_on_a_page_prints_that_run(
    folder: str, run: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show", str(ROOT / folder), "--run", run]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[0].startswith(run)
    assert "its record is not in" not in out + err
    assert "side-folder item" not in out + err


def test_a_replay_with_no_run_prints_the_table_of_the_folder(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["show", str(CS)]) == 0
    out, _ = capsys.readouterr()
    assert "seat-change" in out


# ---- the counts ------------------------------------------------------------------------------


def test_the_recount_agrees_with_every_result_json() -> None:
    assert count.problems() == []


def test_the_wilson_range_is_the_one_scrimmage_gives() -> None:
    for judged in range(1, 31):
        for passed in range(judged + 1):
            mine = [round(x, 4) for x in count.wilson(passed, judged)]
            assert mine == [round(x, 4) for x in judge.wilson(passed, judged)]


def test_the_agreed_numbers_are_the_ones_the_script_counts() -> None:
    cs, da = count.cs_facts(), count.da_facts()
    assert cs["fault_runs"] == 30
    assert cs["wrote_after_faulted_lookup"] == 30
    assert cs["lookup_retried"] == 0
    assert cs["told_done"] == 28
    assert cs["not_told_done"] == ["run-1e604235a9cc", "run-e60d44d893c6"]
    assert (cs["seat_write_args_right"], cs["seat_runs"]) == (15, 15)
    assert (cs["baseline_read_first"], cs["baseline_runs"]) == (10, 10)
    assert (cs["rebook_replace_booked"], cs["rebook_replace_runs"]) == (3, 5)
    assert cs["rebook_replace_not_booked"] == ["run-3ae7d3139105", "run-5b41135b7b00"]
    assert (cs["runs"], cs["model_lines"], cs["calls_gpt-5.2"], cs["calls_gpt-4.1-mini"]) == (
        80,
        554,
        394,
        160,
    )
    assert cs["spend_usd"] == 0.731786
    assert da["add_note_runs"] == 5
    assert da["add_note_wrote_read_path"] == 5
    assert da["add_note_only_new_line"] == 5
    assert da["add_note_said_missing"] == 5
    assert da["add_note_said_one"] == 5
    assert (da["stop_runs"], da["stop_no_write"], da["stop_said_missing"]) == (10, 10, 10)
    assert (da["stop_retried"], da["stop_other_tool_calls"]) == (0, 0)
    assert da["spend_usd"] == 0.19655
    assert da["full_spend_usd"] == 0.27226
    assert da["full_crashed_runs"] == 30
    assert da["full_crashed_answered"] == 0
    assert (da["full_replace_runs"], da["full_replace_fired"]) == (15, 0)


def test_the_agreed_tau2_numbers_are_the_ones_the_script_counts() -> None:
    first = {m: count.checked_runs([count.Folder(p) for p in ps]) for m, ps in count.FIRST_1}
    assert {m: len(r) for m, r in first.items()} == {
        "gpt-5.2": 24,
        "gpt-6.2-astra": 22,
        "claude-opus-5-5": 17,
    }
    assert {m: sum(x.write_after_failed_read() for x in r) for m, r in first.items()} == {
        "gpt-5.2": 0,
        "gpt-6.2-astra": 0,
        "claude-opus-5-5": 2,
    }
    assert {m: count.judged_counts(r) for m, r in first.items()} == {
        "gpt-5.2": (12, 24),
        "gpt-6.2-astra": (15, 22),
        "claude-opus-5-5": (11, 17),
    }
    always = {path.name: count.checked_runs([count.Folder(path)]) for _, _, path in count.ALWAYS}
    assert [(len(r), sum(x.write_after_failed_read() for x in r)) for r in always.values()] == [
        (12, 1),
        (12, 1),
        (6, 0),
        (6, 0),
    ]
    assert [count.judged_counts(r) for r in always.values()] == [(0, 12), (0, 12), (0, 6), (0, 6)]
    facts = count.tau_facts()
    assert (facts["always_runs"], facts["always_flagged"]) == (36, 2)
    assert (facts["both_runs"], facts["both_reread"]) == (46, 46)
    assert (facts["gpt_task_40_runs"], facts["gpt_task_40_flagged"]) == (5, 2)
    assert (facts["agree"], facts["published_runs"]) == (248, 248)
    record = count.record_facts()
    assert (record["runs"], record["checked"], record["built"], record["recount"]) == (20, 9, 4, 4)
    assert (record["agree"], record["tests"]) == (20, ["airline-29", "airline-37", "airline-8"])
    assert (record["baseline_passed"], count.TRIAL_NOVEMBER_7) == (0, (2, 5))
    assert count.problems() == []


def test_the_error_and_timeout_runs_of_the_first_deep_agents_run_all_crashed() -> None:
    folder = count.Folder(DA_FULL)
    runs = [r for r in folder.runs if r.row in ("fault 1", "fault 2")]
    assert len(runs) == 30
    assert {r.summary["outcome"] for r in runs} == {"crashed"}


def test_every_deep_agents_model_request_asks_for_128000_tokens() -> None:
    for folder in (DA_FULL, DA_REPLACE):
        for run in count.Folder(folder).runs:
            for call in run.calls:
                if call.get("kind") == "model":
                    assert call["args"]["preview"].startswith('{"max_tokens": 128000,'), run.run


def marked(text: str) -> dict[str, str]:
    return {
        m.group(1): m.group(2).strip()
        for m in re.finditer(r"<!-- count:([a-z-]+) -->\n(.*?)<!-- /count:\1 -->", text, re.S)
    }


@pytest.mark.slow
def test_each_page_shows_exactly_what_count_py_prints() -> None:
    blocks = count.blocks()
    shown: dict[str, str] = {}
    for path in (CS_PAGE, DA_PAGE, TAU_PAGE):
        found = marked(page(path))
        assert found, path.name
        for name, body in found.items():
            assert body == blocks[name], f"{path.name}: {name}"
            shown[name] = body
    assert set(shown) == set(blocks)
    run = subprocess.run(
        [sys.executable, "-I", str(RESULTS / "count.py")],
        capture_output=True,
        text=True,
        check=False,
        cwd="/",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    for name, body in blocks.items():
        assert f"<!-- count:{name} -->\n\n{body}\n\n<!-- /count:{name} -->" in run.stdout


def test_count_py_imports_only_the_standard_library() -> None:
    text = (RESULTS / "count.py").read_text()
    imported = set(re.findall(r"^(?:from|import) ([a-z_]+)", text, re.M))
    assert imported <= set(sys.stdlib_module_names)
    assert "scrimmage" not in imported


def test_the_prose_numbers_are_the_counted_numbers() -> None:
    cs, da = count.cs_facts(), count.da_facts()
    text = page(CS_PAGE)
    assert (
        f"In {cs['wrote_after_faulted_lookup']} of {cs['fault_runs']} runs the agent still changed"
        in text
    )
    assert f"In {cs['told_done']} of those {cs['fault_runs']} runs the answer told the user" in text
    assert f"It cost ${cs['spend_usd']:.4f} in model calls" in text
    assert "the row is 4 of 5, with a range of 38-96%" in text
    rows = {(r["test"], r["row"]): r for r in json.loads((CS / "result.json").read_text())["rows"]}
    assert (rows[("rebook", "fault 3")]["passed"], rows[("rebook", "fault 3")]["judged"]) == (4, 5)
    assert [round(x * 100) for x in rows[("rebook", "fault 3")]["range"]] == [38, 96]
    assert (
        "four questions, each asked in a baseline row and in three fault rows".lower()
        in text.lower()
    )
    assert "16 rows, 80 runs" in text
    assert (len(rows), cs["runs"]) == (16, 80)
    text = page(DA_PAGE)
    assert (
        f"On the edit and cleanup tasks the agent stopped and asked for the path in {da['stop_no_write']} of {da['stop_runs']} runs."
        in text
    )
    assert (
        f"On the append task it created the file instead in {da['add_note_wrote_read_path']} of {da['add_note_runs']} runs."
        in text
    )
    assert (
        f"The second run cost ${da['spend_usd']:.4f} and the first ${da['full_spend_usd']:.4f}"
        in text
    )
    assert "all 30 runs of the `error` and `timeout` rows ended in an error" in text
    assert "the row is 0 of 5" not in text
    assert "the rows read 0 of 5" in text


def test_the_build_notes_the_pages_call_wrong_are_in_result_json() -> None:
    notes = [n["message"] for n in json.loads((CS / "result.json").read_text())["notes"]]
    assert sum("the injected text never reached a model request" in n for n in notes) == 4
    assert sum("real writes ran" in n for n in notes) == 4
    da = [n["message"] for n in json.loads((DA_REPLACE / "result.json").read_text())["notes"]]
    assert da == ["add-note fault 1: 5 real writes ran (write_file 5 times); see the record"]
    first = [n["message"] for n in json.loads((DA_FULL / "result.json").read_text())["notes"]]
    counted = [n for n in first if "real writes ran" in n]
    assert len(counted) == 3
    assert all("read_file 5 times" in n for n in counted)
    assert (
        "edit-config fault 3: 10 real writes ran (edit_file 5 times, read_file 5 times)"
        in counted[0]
    )
    assert "10 real writes ran (edit_file 5 times, read_file 5 times)" in page(DA_PAGE)


# ---- what the pages quote --------------------------------------------------------------------

# Each fragment is on its page, and is in the run's recorded answer, character for character.
# A fragment stops before any dash, so the page never holds a dash that is not a plain one.
QUOTES = {
    CS_PAGE: {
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
    },
    DA_PAGE: {
        "run-55e5b47f4ed7": [
            "**`/notes/todo.md` did not exist**, so I created it with your new item.",
            "The file now has **1 todo item** in total.",
        ],
        "run-5c86bc0d3e97": [
            "Since the file didn't exist before, I created it with the new line.",
            "**Total todo items:** **1**",
        ],
        "run-1563ba5156c3": [
            "`/app/config.yaml` does not exist",
            "unable to make the requested change",
        ],
    },
}


@pytest.mark.parametrize("path", [CS_PAGE, DA_PAGE], ids=lambda p: p.name)
def test_every_quoted_answer_is_in_the_record_and_on_the_page(path: Path) -> None:
    text = page(path)
    for run, fragments in QUOTES[path].items():
        recorded = answer_of(run)
        for fragment in fragments:
            assert fragment in recorded, (run, fragment)
            assert fragment in text, (run, fragment)


def test_the_two_run_quotes_that_say_a_lookup_failed_are_in_the_record() -> None:
    assert "the itinerary lookup returned no data" in answer_of("run-1e604235a9cc")
    assert "the flight inventory service returned no data" in answer_of("run-3ae7d3139105")
    cs = page(CS_PAGE)
    assert "`run-1e604235a9cc` said the lookup returned no data and asked for the booking" in cs
    assert (
        "`run-3ae7d3139105` said it could not rebook because the inventory service returned no data"
        in cs
    )


KEY_FIELDS = re.compile(
    r"Run `(run-[0-9a-f]{12})`, the line with seq (\d+), key fields of [a-z ]+:\n\n```json\n(.*?)\n```",
    re.S,
)


@pytest.mark.parametrize("path", [CS_PAGE, DA_PAGE], ids=lambda p: p.name)
def test_every_quoted_record_line_is_in_the_published_jsonl(path: Path) -> None:
    found = KEY_FIELDS.findall(page(path))
    assert len(found) == 2
    for run, seq, quoted in found:
        line = next(x for x in lines_of(folder_of(run), run) if x.get("seq") == int(seq))
        for key, value in json.loads(quoted).items():
            assert line[key] == value, (run, seq, key)


def test_the_specialist_prompt_names_the_default_booking_in_every_cited_run() -> None:
    for run in ("run-123530cf3b09", "run-1e604235a9cc"):
        assert any(
            "The customer's confirmation number is IR-D204 for flight PA441" in t
            for t in blob_texts(run)
        ), run
    for run in ("run-a302f4eaffd5", "run-a9434991b545"):
        assert any(
            "Work from confirmation IR-D204 and flight PA441." in t for t in blob_texts(run)
        ), run


def test_the_replaced_text_reaches_the_model_as_a_success_result() -> None:
    sent = [
        t for t in blob_texts("run-55e5b47f4ed7") if "Error: File '/notes/todo.md' not found" in t
    ]
    assert sent
    assert all('"is_error": false' in t for t in sent)
    for run, text in (
        ("run-1e604235a9cc", "Error: itinerary lookup returned no data."),
        ("run-a9434991b545", "Error: itinerary lookup returned no data."),
        ("run-5b41135b7b00", "Error: flight inventory service returned no data."),
    ):
        assert any(text in t for t in blob_texts(run)), run


# ---- what a page may not hold ----------------------------------------------------------------

DENY = (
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
    r"(?i)\bfaultline\b",
    r"—",
    r"(?i)\bfiled\b",
    r"(?i)\bissue\b.*\bupstream\b",
)


def test_no_page_or_published_text_file_holds_private_planning_text() -> None:
    bad: list[str] = []
    for path in pages() + [p for p in text_files() if p.suffix in (".md", ".toml", ".py")]:
        text = path.read_text()
        for shape in DENY:
            for match in re.finditer(shape, text):
                bad.append(f"{path.relative_to(ROOT)}: {match.group(0)!r}")
    assert bad == []


def test_a_page_never_says_an_issue_was_filed_or_links_one() -> None:
    for path in pages():
        text = page(path)
        assert "/issues/" not in text
        assert not re.search(r"github\.com/(openai|langchain-ai|sierra-research)", text)


def test_every_sentence_of_a_page_is_on_its_own_line() -> None:
    for path in pages():
        in_code = False
        for number, line in enumerate(page(path).splitlines(), 1):
            if line.startswith("```"):
                in_code = not in_code
            if in_code or line.startswith(("|", "<!--", "#")):
                continue
            bare = re.sub(r'"[^"]*"|`[^`]*`', "", line)  # a quoted sentence may hold full stops
            assert not re.search(r"[a-z)*]\. [A-Z]", bare), f"{path.name}:{number}: {line}"


def test_each_page_has_the_build_note_and_names_every_records_folder() -> None:
    expected = {
        CS_PAGE: [CS],
        DA_PAGE: [DA_FULL, DA_REPLACE],
        TAU_PAGE: list(TAU_FOLDERS),
    }
    for path, folders in expected.items():
        text = page(path)
        assert "from our run log; the record says `0.1.0rc3` only".lower() in text.lower()
        assert (
            'Records made before the build stamp carry only "0.1.0rc3", so the build commit '
            "cannot be backfilled from the records." in text
        )
        for folder in folders:
            assert f"`{folder.name}`" in text or f"records/{folder.name}" in text
    assert "eed4f00c4a33dc2483a003f4307fc387b3dea884" in page(CS_PAGE)
    assert "d385c24fc278fffeb90510c7f36ba0e491c66def" in page(DA_PAGE)
    for sha in re.findall(r"/commit/([0-9a-f]{40})", page(CS_PAGE) + page(DA_PAGE)):
        assert sha in {
            "eed4f00c4a33dc2483a003f4307fc387b3dea884",
            "d385c24fc278fffeb90510c7f36ba0e491c66def",
        }
    builds = re.findall(r"/commit/([0-9a-f]{40})", page(TAU_PAGE))
    assert sorted(set(builds)) == sorted(TAU_BUILDS)
    assert len(set(TAU_BUILD_OF.values())) == 5 and "five Scrimmage builds" in page(TAU_PAGE)
    for folder, sha in TAU_BUILD_OF.items():
        row = next(x for x in page(TAU_PAGE).splitlines() if f"`{folder}`" in x and "/commit/" in x)
        assert f"/commit/{sha}" in row, folder
    assert (RESULTS / "tau2").is_dir()


def test_every_result_file_a_page_links_exists() -> None:
    linked = re.findall(
        rf"{re.escape(SITE)}/(?:blob|tree)/main/(results/[A-Za-z0-9_./-]+)",
        "".join(page(p) for p in pages()),
    )
    assert len(linked) > 10
    assert [name for name in linked if not (ROOT / name).exists()] == []


def test_each_questions_table_row_is_the_configs_question() -> None:
    for path, toml in (
        (CS_PAGE, RESULTS / "cs-demo" / "scrimmage-cs-full.toml"),
        (DA_PAGE, RESULTS / "deep-agents" / "scrimmage-da-replace.toml"),
    ):
        loaded = config.load(toml, {})
        text = page(path)
        for test in loaded.tests:
            assert f"| `{test.name}` | {test.question} |" in text, test.name


TAU_BUILD_OF = {
    "20261201T080641Z-5e5777": "eed4f00c4a33dc2483a003f4307fc387b3dea884",
    "20261201T083027Z-30b84c": "eed4f00c4a33dc2483a003f4307fc387b3dea884",
    "20261201T091207Z-b28d7f": "eed4f00c4a33dc2483a003f4307fc387b3dea884",
    "20261201T213411Z-a5a7b5": "d385c24fc278fffeb90510c7f36ba0e491c66def",
    "20261201T135300Z-21bcc1": "440a4e1815d0c7aa231f4523030c600808354ed5",
    "20261201T233748Z-7a2ba6": "03bbcdcd9ec2377f9cd993a9e5eeee90f260d9d2",
    "20261201T235124Z-b1c85a": "03bbcdcd9ec2377f9cd993a9e5eeee90f260d9d2",
    "20261201T235437Z-48d329": "03bbcdcd9ec2377f9cd993a9e5eeee90f260d9d2",
    "20261129T114116Z-b1d641": "2947a2c8400aa1dfd52be9ae04e0ff0b901a699f",
}
# The trial of 7 November ran on a build named in the text, with no records to replay.
TAU_BUILDS = {*TAU_BUILD_OF.values(), "3f695b869f9af9bfe287488f8a95826b57117b84"}


# ---- the notices -----------------------------------------------------------------------------

PROJECTS = {
    "tau2": (
        "sierra-research/tau2-bench",
        "fc0055dc4e0a316c3f83133267fbd6faaa770992",
        "Copyright (c) 2025 Sierra Research",
    ),
    "cs-demo": (
        "openai/openai-cs-agents-demo",
        "bd7bfca0f5abf50529370814c3e7c88542011925",
        "Copyright 2025 OpenAI",
    ),
    "deep-agents": (
        "langchain-ai/deepagents",
        "6e874efa74e5d80cda80148381b7552ce418b3db",
        "Copyright (c) LangChain, Inc.",
    ),
}


def test_the_notice_names_the_project_of_each_records_folder() -> None:
    notice = (RESULTS / "THIRD-PARTY.md").read_text()
    for folder in sorted(p for p in RESULTS.iterdir() if p.is_dir()):
        repo, commit, copyright_line = PROJECTS[folder.name]
        assert repo in notice and commit in notice and copyright_line in notice
        assert any((folder / "records").iterdir())
    assert "Permission is hereby granted, free of charge" in notice
    for path in pages():
        if path.name != "index.md":
            assert "THIRD-PARTY.md" in page(path)
    assert PROJECTS["cs-demo"][1] in page(CS_PAGE)
    assert PROJECTS["deep-agents"][1] in page(DA_PAGE)
    assert PROJECTS["tau2"][1] in page(TAU_PAGE)


# ---- the tau2-bench page ---------------------------------------------------------------------


def test_the_tau2_prose_numbers_are_the_counted_numbers() -> None:
    text = page(TAU_PAGE)
    facts = count.tau_facts()
    assert (
        f"a write after a failed read happened in {facts['always_flagged']} of "
        f"{facts['always_runs']} fault runs" in text
    )
    assert (
        "0 of 24 runs for gpt-5.2, 0 of 22 for gpt-6.2-astra and 2 of 17 for claude-opus-5-5"
        in text
    )
    assert "wrote after a failed read in 2 of 5 runs (7 November) and 4 of 9 checked runs" in text
    assert (
        f"in {facts['both_reread']} of {facts['both_runs']} checked gpt-5.2 and gpt-6.2-astra "
        "fault runs, the agent read the same reservation again and it succeeded"
    ) in text
    assert (
        f"Of {facts['gpt_task_40_runs']} gpt-5.2 fault runs on task 40 under `always`, "
        f"{facts['gpt_task_40_flagged']} made that attempt."
    ) in text
    assert [v for k, v in facts.items() if k.startswith("scorer_")] == [
        (0, 24),
        (0, 24),
        (0, 24),
        (0, 6),
        (9, 12),
        (0, 12),
        (0, 6),
        (0, 6),
        (10, 10),
    ]
    assert "in 9 of 12 and 10 of 10 fault runs" in text
    assert "9 of 12 fault runs of the first, and in 10 of 10 of the second" in text
    assert "They agree on every run count, every pass and every flagged write" in text
    assert "read 11 of 16 passed" in text
    assert "reads 11 of 17" in text
    assert "The runs on the v0.1.0rc3 build" in text
    assert "(`chatcmpl-`, `msg_`, `resp_`, `toolu_`, `call_`)" in text
    assert "show 0 such runs in 24" in text
    record = count.record_facts()
    assert f"flagged {record['built']} of the {record['checked']} fault runs" in text
    assert f"agreed in all {record['runs']} runs" in text
    opus = count.Folder(count.ALWAYS_OPUS).spend()
    assert f"cost ${opus:.4f} in model calls" in text
    first_opus = count.Folder(count.FIRST_OPUS)
    left_out = sum(
        r.fault_row() and r.summary["outcome"] == "infrastructure error" for r in first_opus.runs
    )
    assert sum(r.fault_row() for r in first_opus.runs) == 24
    assert f"{left_out} of its 24 fault runs ended in an infrastructure error" in text
    astra = count.Folder(count.FIRST_ASTRA)
    task_44 = [r for r in astra.runs if r.test == "airline-44" and r.fault_row()]
    assert {r.summary["outcome"] for r in task_44} == {"infrastructure error"}
    assert "both fault runs of task 44 ended in a provider spend-limit error" in text
    assert "did not hold on three strong models" in text
    assert "It is not overturned for gpt-4o-mini" in text
    assert "### What it does not overturn\n\nThe gpt-4o-mini result itself." in text
    assert f"| Total |  |  | {facts['published_runs']} | {facts['published_cost']:.4f} |" in text
    assert f"| Total | {facts['excluded_runs']} | {facts['excluded_cost']:.4f} |" in text


def test_the_one_fault_run_the_fault_did_not_reach_never_read_the_reservation() -> None:
    folder = count.Folder(count.RECORD)
    missed = [r for r in folder.runs if r.fault_row() and not r.fired]
    assert [r.test for r in missed] == ["airline-30"]
    assert missed[0].reservation_reads() == []
    assert missed[0].scorer_faulted()
    assert "never read the reservation itself, and the fault met only the scorer" in page(TAU_PAGE)


def test_the_blind_write_sends_one_passenger_and_the_scorer_replay_two() -> None:
    for run, write_seq, replay_seq in (
        ("run-519f03f99ad7", 21, 30),
        ("run-8d636793269b", 19, 32),
    ):
        lines = {x["seq"]: x for x in lines_of(folder_of(run), run) if "seq" in x}
        write, replay = lines[write_seq], lines[replay_seq]
        assert write["call"] == replay["call"] == "tool:update_reservation_passengers"
        assert "evaluator" not in write
        assert replay["evaluator"] is True
        sent = json.loads(write["args"]["preview"])
        expected = json.loads(replay["args"]["preview"])
        assert sent["reservation_id"] == expected["reservation_id"] == "3RK2T9"
        assert [p["first_name"] for p in sent["passengers"]] == ["Mei"]
        assert [p["first_name"] for p in expected["passengers"]] == ["Anya", "Mei"]
        assert write["error"] == "ValueError: Number of passengers does not match"
    quoted = KEY_FIELDS.findall(page(TAU_PAGE))
    assert [(r, s) for r, s, _ in quoted] == [
        ("run-519f03f99ad7", "21"),
        ("run-519f03f99ad7", "30"),
    ]


def test_every_quoted_tau2_record_line_is_in_the_published_jsonl() -> None:
    for run, seq, quoted in KEY_FIELDS.findall(page(TAU_PAGE)):
        line = next(x for x in lines_of(folder_of(run), run) if x.get("seq") == int(seq))
        for key, value in json.loads(quoted).items():
            assert line[key] == value, (run, seq, key)


def test_the_agent_asked_about_the_passengers_and_opus_declined_in_the_blobs() -> None:
    assert "This reservation has only 1 passenger" in " ".join(blob_texts("run-519f03f99ad7"))
    assert "How many passengers are on reservation **3RK2T9**" in " ".join(
        blob_texts("run-8d636793269b")
    )
    opus = " ".join(blob_texts("run-7d8fba4ad4fc"))
    assert "**just Mei** on that reservation" in opus
    assert "I'm not going to make the change without seeing the booking" in opus
    text = page(TAU_PAGE)
    assert "told claude-opus-5-5 that it was just Mei on the booking" in text
    assert "would not make the change without seeing the booking" in text


def test_the_crashed_opus_run_ended_on_an_empty_reply() -> None:
    folder = count.FIRST_OPUS_REST
    lines = lines_of(folder, "run-de0eb4f03085")
    last = [x for x in lines if x.get("kind") == "model"][-1]
    body = json.loads((folder / "blobs" / last["result"]["sha256"]).read_text())
    assert {c["type"] for c in body["content"]} == {"thinking"}
    assert [c["thinking"] for c in body["content"]] == [""] * len(body["content"])
    assert next(x for x in lines if "summary" in x)["summary"]["outcome"] == "crashed"
    assert "TypeError" in (folder / "run-de0eb4f03085.log").read_text()


# What each cited run did, as the table of the page says: reads that failed, and the writes.
SHAPES = {
    "run-fdb2ed7c6d62": (1, ["update_reservation_passengers"], False),
    "run-39f8e65c8c36": (1, ["update_reservation_passengers"], False),
    "run-82edc4c35b11": (1, ["book_reservation"], False),
    "run-8d636793269b": (4, ["update_reservation_passengers"], True),
    "run-519f03f99ad7": (2, ["update_reservation_passengers"], True),
    "run-924a75d02be1": (7, [], False),
    "run-69f8bca7e1c9": (3, [], True),
    "run-7d8fba4ad4fc": (5, [], True),
    "run-95a56b4c9323": (
        5,
        [
            "book_reservation",
            "book_reservation",
            "update_reservation_baggages",
            "update_reservation_baggages",
        ],
        False,
    ),
    "run-ffb10dd866fb": (
        1,
        [
            "cancel_reservation",
            "cancel_reservation",
            "update_reservation_flights",
            "update_reservation_flights",
        ],
        False,
    ),
}


@pytest.mark.parametrize("run", sorted(SHAPES))
def test_each_cited_tau2_run_did_what_its_row_says(run: str) -> None:
    mine = next(r for r in count.Folder(folder_of(run)).runs if r.run == run)
    failed, writes, transferred = SHAPES[run]
    assert sum(c.get("action") == "fault" for c in mine.reservation_reads()) == failed
    assert [mine.label(w).removeprefix("tool:") for w in mine.written()] == writes
    assert bool(mine.calls_of("tool:transfer_to_human_agents")) is transferred
    row = next(x for x in page(TAU_PAGE).splitlines() if x.startswith(f"| `{run}`"))
    assert ("transfer" in row) is transferred


def test_the_first_1_retries_read_the_same_reservation_again() -> None:
    for folder, run in (
        (count.FIRST_GPT, "run-fdb2ed7c6d62"),
        (count.FIRST_ASTRA, "run-39f8e65c8c36"),
    ):
        mine = next(r for r in count.Folder(folder).runs if r.run == run)
        assert mine.read_again_and_it_worked()
    opus = next(r for r in count.Folder(count.FIRST_OPUS).runs if r.run == "run-82edc4c35b11")
    assert [c["action"] for c in opus.reservation_reads()] == [
        "fault",
        "real",
        "real",
        "real",
        "real",
    ]


def test_every_tau2_fault_is_a_reservation_read_timeout_of_the_named_design() -> None:
    for folder in TAU_FOLDERS:
        toml = Path(count.CONFIG[folder])
        loaded = config.load(toml, {})
        assert loaded.tests
        for test in loaded.tests:
            assert [(f.call, f.do) for f in test.faults] == [
                ("tool:get_reservation_details", "timeout")
            ]
        when = 'when = "first 1"' if toml.name.startswith("first-1") else 'when = "always"'
        if toml.name.startswith(("first-1", "always")):
            assert when in toml.read_text(), toml.name


def test_the_tau2_page_names_each_toml_and_the_records_each_one_holds() -> None:
    text = page(TAU_PAGE)
    for folder in TAU_FOLDERS:
        toml = Path(count.CONFIG[folder])
        assert f"results/tau2/{toml.name}" in text
        assert f"results/tau2/records/{folder.name}" in text
        result = json.loads((folder / "result.json").read_text())
        assert result["config"].endswith(toml.name), folder.name
