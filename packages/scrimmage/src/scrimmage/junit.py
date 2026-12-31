"""Writes the results as JUnit XML, the format that CI systems read."""

import re
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

# XML cannot hold these characters, such as the codes that color a text in the terminal.
NOT_IN_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


@dataclass(frozen=True)
class Result:
    """The result of one test, over all its runs."""

    name: str
    passed: bool
    text: str  # what the screen shows
    duration_seconds: float


def write_report(file: Path, results: list[Result], details: Path) -> None:
    """Write one test case for each test. A failed one names the folder with the details."""
    failed = sum(not result.passed for result in results)
    suite = ElementTree.Element(
        "testsuite",
        name="scrimmage",
        tests=str(len(results)),
        failures=str(failed),
        time=f"{sum(result.duration_seconds for result in results):.3f}",
    )
    for result in results:
        case = ElementTree.SubElement(
            suite,
            "testcase",
            classname="scrimmage",
            name=clean(result.name),
            time=f"{result.duration_seconds:.3f}",
        )
        if not result.passed:
            message = clean(result.text.split("\n", 1)[0])
            failure = ElementTree.SubElement(case, "failure", message=message)
            failure.text = clean(f"{result.text}\n\nDetails: {details}")
    file.parent.mkdir(parents=True, exist_ok=True)
    ElementTree.ElementTree(suite).write(file, encoding="utf-8", xml_declaration=True)


def clean(text: str) -> str:
    return NOT_IN_XML.sub("?", text)
