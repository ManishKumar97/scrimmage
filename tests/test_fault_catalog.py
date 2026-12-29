"""Every fault Scrimmage can inject is in the catalog, which names where each was seen."""

import tomllib
from pathlib import Path

from scrimmage.config import FAULTS

TEXT = (Path(__file__).parents[1] / "docs" / "fault-catalog.toml").read_text()
CATALOG = tomllib.loads(TEXT)
ORIGINS = {"public incident", "trace", "provider docs", "documented mechanism"}


def test_every_fault_in_the_catalog_names_its_origin_and_source() -> None:
    assert set(CATALOG) == {"fault"}
    for fault in CATALOG["fault"]:
        assert set(fault) == {"name", "origin", "source"}, fault
        assert fault["origin"] in ORIGINS, fault
        assert fault["source"].strip(), fault


def test_every_fault_scrimmage_can_inject_is_in_the_catalog_once() -> None:
    names = [fault["name"] for fault in CATALOG["fault"]]
    assert len(names) == len(set(names))
    assert set(FAULTS) <= set(names)


def test_the_comment_in_the_catalog_explains_every_origin() -> None:
    comment = "\n".join(line for line in TEXT.splitlines() if line.startswith("#"))
    for origin in ORIGINS:
        assert f'"{origin}"' in comment
