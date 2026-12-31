"""Tests of the JUnit report."""

import shutil
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scrimmage import cli, junit

PROGRAMS = Path(__file__).parent / "programs"


def test_the_report_has_every_test_and_why_it_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(shutil.copytree(PROGRAMS / "intermittent_failure", tmp_path / "program"))
    assert cli.main(["test", "--junit-xml", "reports/scrimmage.xml"]) == 1
    [folder] = Path("scrimmage-runs").glob("2*")
    suite = ElementTree.parse("reports/scrimmage.xml").getroot()
    assert (suite.tag, suite.get("tests"), suite.get("failures")) == ("testsuite", "2", "1")
    passed, failed = suite
    assert (passed.get("name"), len(passed)) == ("two-passes-required", 0)
    assert failed.get("name") == "all-passes-required"
    assert float(failed.get("time") or 0) > 0
    [failure] = failed
    title = "FAIL all-passes-required 2 of 5 runs passed, 5 required"
    assert failure.get("message") == title
    assert failure.text == (
        f"{title}\n"
        "     2 runs (2, 3): TimeoutError: no response from the model\n"
        "     1 run (4): answer: expected 'shipped', actual 'Please contact support.'\n"
        f"\nDetails: {folder}"
    )


def test_a_character_that_xml_cannot_hold_does_not_break_the_report(tmp_path: Path) -> None:
    file = tmp_path / "report.xml"
    text = "FAIL t \x1b[31mred\x00 <b> & 'Größe' 😀 \ud800"
    junit.write_report(file, [junit.Result("t", False, text, 1.5)], tmp_path)
    failure = ElementTree.parse(file).getroot().find("testcase/failure")
    assert failure is not None
    assert failure.get("message") == "FAIL t ?[31mred? <b> & 'Größe' 😀 ?"
