"""The weekly price check opens an issue when OpenAI's pricing page changes, and does no more."""

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

TOOLS = Path(__file__).parent.parent / "tools"
WORKFLOW_TEXT = (TOOLS.parent / ".github" / "workflows" / "prices-check.yml").read_text()
WORKFLOW = yaml.safe_load(WORKFLOW_TEXT)
JOB = WORKFLOW["jobs"]["check"]

PRICES = '{"rows":[1,[[1,[[0,"model-a"],[0,1],[0,2]]]]]}'
PAGE = f'<astro-island props="{html.escape(PRICES)}"></astro-island>'
PAGE_HASH = hashlib.sha256(PRICES.encode()).hexdigest()
OLD_HASH = "0" * 64

CHANGED = "OpenAI's pricing page changed: check prices.toml"
FETCH_FAILED = "Prices check cannot fetch OpenAI's pricing page"
# The login gh filters on. gh shows this author as app/github-actions, and that finds no issue.
BOT = "github-actions[bot]"

FAKE_CURL = """#!/bin/bash
while [ $# -gt 0 ]; do
  [ "$1" = "--output" ] && cp "$FAKE_PAGE" "$2"
  shift
done
printf '%s' "$FAKE_STATUS"
exit "$FAKE_CURL_EXIT"
"""
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys

command, options = sys.argv[1:3], dict(zip(sys.argv[3::2], sys.argv[4::2]))
if command == ["issue", "list"]:
    wanted = [options["--author"], options["--state"]]
    issues = json.loads(os.environ["FAKE_ISSUES"])
    print(json.dumps([{"title": title} for title, *found in issues if found == wanted]))
elif command == ["issue", "create"]:
    with open("created.jsonl", "a") as file:
        print(json.dumps([options["--title"], options["--body"]]), file=file)
else:
    sys.exit(f"unexpected gh command {command}")
"""


def run_check(
    folder: Path,
    page: str = PAGE,
    known_hash: str = OLD_HASH,
    issues: list[tuple[str, str, str]] | None = None,
    curl_exit: int = 0,
    status: str = "200",
    fingerprint_script: str | None = None,
) -> tuple[int, list[list[str]]]:
    """Run the workflow's script. Return its exit code and the title and body of each new issue."""
    (folder / "tools").mkdir()
    shutil.copy(TOOLS / "pricing_fingerprint.py", folder / "tools")
    if fingerprint_script is not None:
        (folder / "tools" / "pricing_fingerprint.py").write_text(fingerprint_script)
    (folder / "tools" / "pricing-fingerprint.txt").write_text(f"{known_hash} 2026-01-01\n")
    (folder / "fake.html").write_text(page)
    for name, script in (("curl", FAKE_CURL), ("gh", FAKE_GH)):
        (folder / name).write_text(script)
        (folder / name).chmod(0o755)

    (step,) = [step for step in JOB["steps"] if "run" in step]
    env = {
        **step["env"],
        "PATH": f"{folder}:{os.environ['PATH']}",
        "FAKE_PAGE": str(folder / "fake.html"),
        "FAKE_STATUS": status,
        "FAKE_CURL_EXIT": str(curl_exit),
        "FAKE_ISSUES": json.dumps(issues or []),
    }
    result = subprocess.run(["bash", "-c", step["run"]], cwd=folder, env=env)
    created = folder / "created.jsonl"
    lines = created.read_text().splitlines() if created.exists() else []
    return result.returncode, [json.loads(line) for line in lines]


def test_the_check_runs_every_week_and_by_hand() -> None:
    # PyYAML reads the key `on` as True.
    assert WORKFLOW[True] == {"schedule": [{"cron": "17 6 * * 1"}], "workflow_dispatch": None}


def test_the_check_may_only_read_the_code_and_write_issues() -> None:
    assert WORKFLOW["permissions"] == {"contents": "read", "issues": "write"}
    assert list(WORKFLOW["jobs"]) == ["check"]
    assert "permissions" not in JOB
    assert re.findall(r"\bsecrets\b\S*", WORKFLOW_TEXT, re.IGNORECASE) == ["secrets.GITHUB_TOKEN"]


def test_a_page_that_never_answers_cannot_hold_the_job() -> None:
    assert JOB["timeout-minutes"] == 10
    assert "--max-time 60" in WORKFLOW_TEXT


@pytest.mark.slow
def test_a_changed_page_opens_an_issue(tmp_path: Path) -> None:
    # A closed issue or one from another person must not silence the alert.
    issues = [(CHANGED, BOT, "closed"), (CHANGED, "someone-else", "open")]
    exit_code, created = run_check(tmp_path, issues=issues)
    assert exit_code == 0
    [(title, body)] = created
    assert title == CHANGED
    assert OLD_HASH in body
    assert PAGE_HASH in body
    assert "https://developers.openai.com/api/docs/pricing" in body


@pytest.mark.slow
def test_an_unchanged_page_opens_no_issue(tmp_path: Path) -> None:
    assert run_check(tmp_path, known_hash=PAGE_HASH) == (0, [])


@pytest.mark.slow
def test_a_page_without_prices_opens_an_issue(tmp_path: Path) -> None:
    exit_code, created = run_check(tmp_path, page="<html></html>")
    assert exit_code == 0
    [(title, body)] = created
    assert title == CHANGED
    assert "Page shape changed" in body


@pytest.mark.slow
def test_a_failed_fetch_opens_its_own_issue_and_fails_the_job(tmp_path: Path) -> None:
    issues = [(CHANGED, BOT, "open")]
    exit_code, created = run_check(tmp_path, issues=issues, curl_exit=22, status="403")
    assert exit_code == 1
    [(title, body)] = created
    assert title == FETCH_FAILED
    assert "curl exit code: 22" in body
    assert "HTTP status: 403" in body


@pytest.mark.slow
@pytest.mark.parametrize(
    ("title", "curl_exit", "job_exit"), [(CHANGED, 0, 0), (FETCH_FAILED, 28, 1)]
)
def test_an_issue_that_is_still_open_is_not_opened_again(
    tmp_path: Path, title: str, curl_exit: int, job_exit: int
) -> None:
    result = run_check(tmp_path, issues=[(title, BOT, "open")], curl_exit=curl_exit)
    assert result == (job_exit, [])


@pytest.mark.slow
def test_a_crash_of_the_fingerprint_script_fails_the_job(tmp_path: Path) -> None:
    assert run_check(tmp_path, fingerprint_script="raise SystemExit(2)") == (2, [])
