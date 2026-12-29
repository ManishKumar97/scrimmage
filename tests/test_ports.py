"""The helper that gives each test a free port, also when test processes run side by side."""

import multiprocessing
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

import ports


@pytest.fixture
def claims(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The path of a claims folder for one test, which also has only three ports to draw from."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(ports, "RANGE_FILE", tmp_path / "missing")
    # Below the ports that other tests use at the same time.
    monkeypatch.setattr(ports, "LOW", 19000)
    monkeypatch.setattr(ports, "HIGH", 19003)
    monkeypatch.setattr(ports, "held", [])
    yield tmp_path / "scrimmage-test-ports"
    for file in ports.held:
        os.close(file)


@pytest.mark.parametrize(
    ("kernel_range", "end"), [("24000\t60999\n", 24000), ("49152 65535\n", ports.HIGH)]
)
def test_test_ports_stay_below_the_kernels_own_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kernel_range: str, end: int
) -> None:
    monkeypatch.setattr(ports, "RANGE_FILE", tmp_path / "range")
    ports.RANGE_FILE.write_text(kernel_range)
    assert ports.port_range() == range(ports.LOW, end)


def test_no_room_below_the_kernels_range_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ports, "RANGE_FILE", tmp_path / "range")
    ports.RANGE_FILE.write_text("10000 60999\n")
    with pytest.raises(RuntimeError, match="no test port is left"):
        ports.free_port()


def test_the_claims_folder_is_private(claims: Path) -> None:
    assert ports.claims_dir() == claims
    assert claims.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("mode", [0o750, 0o705])
def test_a_claims_folder_open_to_others_is_refused(claims: Path, mode: int) -> None:
    claims.mkdir()
    claims.chmod(mode)
    with pytest.raises(RuntimeError, match="expected 0700"):
        ports.claims_dir()


def test_a_claims_folder_of_another_user_is_refused(
    claims: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claims.mkdir(mode=0o700)
    another_user = os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: another_user)
    with pytest.raises(RuntimeError, match="owned by uid"):
        ports.claims_dir()


def test_a_link_as_the_claims_folder_is_refused(claims: Path, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir(mode=0o700)
    claims.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(RuntimeError, match="not a directory"):
        ports.claims_dir()


def test_each_free_port_is_given_once_and_a_link_is_never_opened(
    claims: Path, tmp_path: Path
) -> None:
    (tmp_path / "elsewhere").touch()
    (ports.claims_dir() / "19000").symlink_to(tmp_path / "elsewhere")
    assert {ports.free_port(), ports.free_port()} == {19001, 19002}
    with pytest.raises(RuntimeError, match="no free port"):
        ports.free_port()


def test_a_port_must_also_be_free_at_the_second_address(claims: Path) -> None:
    # This machine does not own the address, so no port is free there.
    with pytest.raises(RuntimeError, match="no free port"):
        ports.free_port(also="203.0.113.1")
    assert ports.held == []


def claim_ports(count: int) -> list[int]:
    return [ports.free_port() for _ in range(count)]


@pytest.mark.slow
def test_processes_side_by_side_never_share_a_port() -> None:
    with multiprocessing.get_context("spawn").Pool(8) as pool:
        results = pool.map(claim_ports, [25] * 8)
    assert len({port for claimed in results for port in claimed}) == 200
