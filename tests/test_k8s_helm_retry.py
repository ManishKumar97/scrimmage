"""Cluster.helm tries a failed chart download again and nothing else. No cluster is needed:
the command runner is replaced."""

import subprocess
from pathlib import Path

import pytest

from k8s import cluster as kubernetes
from k8s.cluster import Cluster, ClusterError

FETCH = "Error: INSTALLATION FAILED: failed to fetch https://example.test/chart.tgz : 618"


class FakeRun:
    """Stands in for `run`: each call returns or raises the next outcome."""

    def __init__(self, outcomes: list[str | None]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    def __call__(self, command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        outcome = self.outcomes[self.calls]
        self.calls += 1
        if outcome is not None:
            raise ClusterError(f"{' '.join(command)} exited 1\n{outcome}")
        return subprocess.CompletedProcess(command, 0, "", "")


def cluster_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcomes: list[str | None]
) -> tuple[Cluster, FakeRun, list[float]]:
    fake = FakeRun(outcomes)
    sleeps: list[float] = []
    monkeypatch.setattr(kubernetes, "run", fake)
    monkeypatch.setattr(kubernetes.time, "sleep", sleeps.append)
    monkeypatch.setattr(kubernetes.tempfile, "mkdtemp", lambda **_: str(tmp_path))
    return Cluster(), fake, sleeps


def test_a_failed_fetch_is_tried_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cluster, fake, sleeps = cluster_with(monkeypatch, tmp_path, [FETCH, None])
    cluster.helm("install", "calico")
    assert fake.calls == 2
    assert len(sleeps) == 1


def test_three_failed_fetches_raise_the_last_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    outcomes: list[str | None] = [f"{FETCH}1", f"{FETCH}2", f"{FETCH}3"]
    cluster, fake, sleeps = cluster_with(monkeypatch, tmp_path, outcomes)
    with pytest.raises(ClusterError, match=r"chart\.tgz : 6183"):
        cluster.helm("install", "calico")
    assert fake.calls == 3
    assert len(sleeps) == 2


@pytest.mark.parametrize(
    "message",
    [
        "Error: cannot re-use a name that is still in use",
        "Error: INSTALLATION FAILED: timed out waiting for the condition",
        "Error: failed to download chart",
        "Error: failed to fetch values",
    ],
)
def test_another_failure_is_not_tried_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, message: str
) -> None:
    outcomes: list[str | None] = [message, None]
    cluster, fake, sleeps = cluster_with(monkeypatch, tmp_path, outcomes)
    with pytest.raises(ClusterError, match=message.removeprefix("Error: ")):
        cluster.helm("install", "calico")
    assert fake.calls == 1
    assert sleeps == []
