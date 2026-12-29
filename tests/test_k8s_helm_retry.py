"""Our test cluster tries a failed Helm chart download again, and nothing else."""

import subprocess
import tempfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from k8s import cluster as kubernetes
from k8s.cluster import Cluster, ClusterError

DOWNLOAD_FAILED = "INSTALLATION FAILED: failed to fetch https://example.test/chart.tgz"
SUCCESS = subprocess.CompletedProcess([], 0, "", "")


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mock:
    """Stands in for the function that runs a command, so no Helm is needed."""
    run = Mock()
    monkeypatch.setattr(kubernetes, "run", run)
    monkeypatch.setattr(kubernetes.time, "sleep", Mock())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return run


def test_a_failed_download_is_tried_again_after_a_wait(
    run: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    wait = Mock()
    monkeypatch.setattr(kubernetes.time, "sleep", wait)
    run.side_effect = [ClusterError(DOWNLOAD_FAILED), SUCCESS]
    assert Cluster().helm("install", "calico") is SUCCESS
    assert run.call_count == 2
    wait.assert_called_once()


def test_the_third_failed_download_is_final(run: Mock) -> None:
    run.side_effect = [ClusterError(f"{DOWNLOAD_FAILED} {attempt}") for attempt in (1, 2, 3)]
    with pytest.raises(ClusterError, match=r"chart\.tgz 3"):
        Cluster().helm("install", "calico")


@pytest.mark.parametrize(
    "message", ["timed out waiting for the condition", "failed to fetch values"]
)
def test_another_failure_is_not_tried_again(run: Mock, message: str) -> None:
    run.side_effect = [ClusterError(message), SUCCESS]
    with pytest.raises(ClusterError, match=message):
        Cluster().helm("install", "calico")
