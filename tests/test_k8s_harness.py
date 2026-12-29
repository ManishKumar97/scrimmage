"""What our Kubernetes test setup refuses and never touches, and what its manifests hold."""

import json
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any

import pytest

from compose import harness
from k8s import cluster as kubernetes
from k8s.cluster import Cluster, ClusterError
from k8s.workloads import MANIFEST_FILES, WORKLOAD_KINDS, documents, pod_spec
from scrimmage.config import load

K8S_FOLDER = Path(kubernetes.__file__).parent
NODE_IMAGE = tomllib.loads((K8S_FOLDER / "versions.toml").read_text())["node"]["image"]
GB_IN_KB = 1024 * 1024


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Cluster:
    """The cluster of lane 2, never created, with its files in tmp_path."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("SCRIMMAGE_LANE", "2")
    return Cluster()


@pytest.fixture
def commands(cluster: Cluster, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Records each command the setup would run, and runs none of them."""
    recorded: list[list[str]] = []

    def record(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        recorded.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(kubernetes, "run", record)
    return recorded


# Creating and deleting a cluster


def test_an_older_kind_is_refused_naming_the_pinned_one() -> None:
    with pytest.raises(ClusterError, match=r"v0\.33\.0"):
        kubernetes.require_kind_version("kind v0.26.0 go1.23 linux/amd64")
    kubernetes.require_kind_version("kind v0.33.0 go1.26 linux/amd64")
    kubernetes.require_kind_version("kind v0.34.2 go1.26 linux/amd64")


def test_a_host_route_inside_the_pod_range_is_named() -> None:
    routes = [{"dst": "default", "dev": "eth0"}, {"dst": "192.168.5.0/24", "dev": "wg0"}]
    assert kubernetes.route_overlap(routes) == "192.168.5.0/24 (dev wg0)"
    assert kubernetes.route_overlap([{"dst": "default"}, {"dst": "172.18.0.0/16"}]) is None


def test_each_lane_has_cluster_names_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCRIMMAGE_LANE", raising=False)
    assert kubernetes.cluster_name() == "scrimmage-1"
    monkeypatch.setenv("SCRIMMAGE_LANE", "2")
    assert kubernetes.cluster_name() == "scrimmage-2"
    assert kubernetes.cluster_name(kubernetes.scratch_name("kc")) == "scrimmage-2-kc"
    assert kubernetes.is_ours("scrimmage-2")
    assert kubernetes.is_ours("scrimmage-2-kc")
    assert not kubernetes.is_ours("scrimmage-22")
    assert not kubernetes.is_ours("scrimmage-3-kc")
    # A lane with a hyphen could take the name of another lane's scratch cluster.
    monkeypatch.setenv("SCRIMMAGE_LANE", "2-kc")
    with pytest.raises(ClusterError, match="SCRIMMAGE_LANE"):
        kubernetes.lane()


def test_with_little_memory_another_projects_cluster_is_named_and_left_alone(
    cluster: Cluster, commands: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kubernetes, "running_clusters", lambda: ["aiopslab", "scrimmage-3"])
    monkeypatch.setattr(kubernetes, "memory_available_kb", lambda: 8 * GB_IN_KB)
    cluster.reserve_room()
    monkeypatch.setattr(kubernetes, "memory_available_kb", lambda: 1 * GB_IN_KB)
    with pytest.raises(ClusterError, match="aiopslab"):
        cluster.reserve_room()
    assert commands == []


def test_a_session_does_not_wait_for_its_own_clusters(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kubernetes, "memory_available_kb", lambda: 1 * GB_IN_KB)
    monkeypatch.setattr(kubernetes, "running_clusters", lambda: ["scrimmage-2-kp", "scrimmage-2"])
    monkeypatch.setattr(kubernetes, "ROOM_WAIT_S", 0)  # a wait would fail at once
    Cluster("2-mn").reserve_room()


def test_create_and_delete_name_the_session_kubeconfig(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without it, kind would write to the kubeconfig of the person who runs the tests."""
    calls: list[tuple[list[str], dict[str, str]]] = []

    def record(command: list[str], *, env: dict[str, str], **_: object) -> None:
        calls.append((command, env))

    monkeypatch.setattr(kubernetes, "run", record)
    cluster.create()
    cluster.delete()
    assert [command[:3] for command, _ in calls] == [
        ["kind", "create", "cluster"],
        ["kind", "delete", "cluster"],
    ]
    for command, env in calls:
        assert command[command.index("--name") + 1] == "scrimmage-2"
        assert command[command.index("--kubeconfig") + 1] == str(cluster.kubeconfig)
        assert env["KUBECONFIG"] == str(cluster.kubeconfig)
        assert env["KIND_EXPERIMENTAL_DOCKER_NETWORK"] == "scrimmage-kind"


def test_cleanup_removes_only_our_own_unused_network(
    commands: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ClusterError, match="kind"):
        kubernetes.remove_network("kind")
    monkeypatch.setattr(kubernetes, "running_clusters", lambda: ["scrimmage-3"])
    kubernetes.remove_network_if_unused()
    assert commands == []
    monkeypatch.setattr(kubernetes, "running_clusters", lambda: ["aiopslab"])
    kubernetes.remove_network_if_unused()
    assert commands == [["docker", "network", "rm", "scrimmage-kind"]]


def test_a_crd_with_no_conditions_yet_is_waited_for_not_failed(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Calico CRD flake, where a new CRD had no status.conditions for a moment."""
    replies = [
        (1, {}),  # not found yet
        (0, {"metadata": {"name": "x"}}),
        (0, {"status": {"conditions": None}}),  # the reply the flake met
        (0, {"status": {"conditions": [{"type": "NamesAccepted", "status": "True"}]}}),
        (0, {"status": {"conditions": [{"type": "Established", "status": "True"}]}}),
    ]

    def next_reply(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        assert command[:3] == ["kubectl", "get", "crd"]
        exit_code, reply = replies.pop(0)
        return subprocess.CompletedProcess(command, exit_code, json.dumps(reply), "")

    monkeypatch.setattr(kubernetes, "run", next_reply)
    monkeypatch.setattr(kubernetes.time, "sleep", lambda _: None)
    cluster.wait_until("the CRD", lambda: cluster.crd_established("x"), timeout=60)
    assert replies == []


# The certificate Secrets


@pytest.mark.slow
def test_the_control_secrets_hold_the_new_certificate_and_its_folder_is_removed(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real scrimmage cert runs, and only the kubectl commands are recorded."""
    real_run = kubernetes.run
    folder = cluster.folder / "cert-ns1"
    created: list[list[str]] = []

    def record_kubectl(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if command[0] != "kubectl":
            names = [command[i + 1] for i, word in enumerate(command) if word == "--name"]
            assert names == ["scrimmage", "scrimmage.ns1.svc", "scrimmage.ns1.svc.cluster.local"]
            return real_run(command, **options)
        files = {path.name for path in folder.iterdir()}
        assert files == {"ca.pem", "server.key", "server.pem"}
        created.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(kubernetes, "run", record_kubectl)
    cluster.control_secrets("ns1")
    assert created == [
        [
            "kubectl", "create", "secret", "tls", "scrimmage-control-tls", "-n", "ns1",
            "--cert", str(folder / "server.pem"), "--key", str(folder / "server.key"),
        ],
        [
            "kubectl", "create", "secret", "generic", "scrimmage-ca-cert", "-n", "ns1",
            f"--from-file=ca.crt={folder / 'ca.pem'}",
        ],
    ]  # fmt: skip
    assert not folder.exists()
    assert cluster.folder.is_dir()


def test_a_failed_create_still_removes_the_certificate_folder(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = cluster.folder / "cert-ns1"

    def refuse_kubectl(command: list[str], **_: object) -> None:
        if command[0] == "kubectl":
            raise ClusterError("kubectl create secret exited 1")
        folder.mkdir()
        (folder / "server.key").write_text("key")

    monkeypatch.setattr(kubernetes, "run", refuse_kubectl)
    with pytest.raises(ClusterError, match="exited 1"):
        cluster.control_secrets("ns1")
    assert not folder.exists()


# The manifests, read without a cluster


def test_the_node_image_is_pinned_by_digest_and_the_namespace_uses_its_version() -> None:
    assert "@sha256:" in NODE_IMAGE
    assert f"image: {NODE_IMAGE}" in (K8S_FOLDER / "kind.yaml").read_text()

    version = NODE_IMAGE.split(":")[1].split("@")[0]  # such as v1.36.1
    minor_version = version.rpartition(".")[0]
    (namespace,) = documents(K8S_FOLDER / "manifests" / "namespace.yaml")
    labels = namespace["metadata"]["labels"]
    for mode in ("enforce", "warn", "audit"):
        assert labels[f"pod-security.kubernetes.io/{mode}"] == "restricted"
        assert labels[f"pod-security.kubernetes.io/{mode}-version"] == minor_version


def test_the_manifests_are_the_files_the_harness_applies() -> None:
    applied = {*kubernetes.FOUNDATION, *kubernetes.WORKLOADS, "runner-job.yaml", "reader.yaml"}
    # One test each applies these in place of agent.yaml.
    replacements = {"agent-pythonpath.yaml", "agent-egress.yaml"}
    files = {path.name for path in MANIFEST_FILES}
    assert files == applied | replacements | {"namespace.yaml"}


WORKLOADS = [
    (path.name, document)
    for path in MANIFEST_FILES
    for document in documents(path)
    if document["kind"] in WORKLOAD_KINDS
]


def test_every_workload_holds_what_pod_security_does_not_check() -> None:
    assert [(file, doc["kind"], doc["metadata"]["name"]) for file, doc in WORKLOADS] == [
        ("agent-egress.yaml", "Deployment", "acme-agent"),
        ("agent-pythonpath.yaml", "Deployment", "acme-agent"),
        ("agent.yaml", "Deployment", "acme-agent"),
        ("fake-model.yaml", "Deployment", "fake-model"),
        ("reader.yaml", "Pod", "reader"),
        ("runner-job.yaml", "Job", "scrimmage-test"),
    ]
    tags = kubernetes.Tags("built:1", "built:2", "built:3", "built:4")
    for file, document in WORKLOADS:
        spec = pod_spec(document)
        assert spec["automountServiceAccountToken"] is False, file
        if any("secret" in volume for volume in spec.get("volumes", [])):
            assert spec["securityContext"]["fsGroup"], file
        for container in spec["containers"]:
            assert container["securityContext"]["readOnlyRootFilesystem"] is True, file
            assert container["resources"]["requests"].keys() >= {"cpu", "memory"}, file
            assert "memory" in container["resources"]["limits"], file
            # The image is one we built, never one of the same name from the internet.
            assert container["imagePullPolicy"] == "Never", file
            assert tags.render(container["image"]).startswith("built:"), file


def test_no_service_account_gets_an_api_token() -> None:
    accounts = documents(K8S_FOLDER / "manifests" / "service-accounts.yaml")
    assert accounts
    for account in accounts:
        assert account["kind"] == "ServiceAccount"
        assert account["automountServiceAccountToken"] is False


def test_the_agent_gets_the_certificate_authority_and_never_a_key() -> None:
    (agent,) = (pod_spec(document) for file, document in WORKLOADS if file == "agent.yaml")
    (secret,) = (volume["secret"] for volume in agent["volumes"] if volume["name"] == "ca")
    assert secret["secretName"] == "scrimmage-ca-cert"
    assert secret["items"] == [{"key": "ca.crt", "path": "ca.pem"}]


def test_the_jobs_file_is_valid_and_its_tests_are_the_examples() -> None:
    config = load(K8S_FOLDER / "scrimmage.toml", {"POD_IP": "10.0.0.5"})
    assert config.agent.service == "http://acme-agent:8000/chat"
    assert config.agent.control == "10.0.0.5:7700"
    assert [model.host for model in config.agent.model_hosts] == ["fake-model"]
    example = (harness.EXAMPLE / "scrimmage.toml").read_text()
    tests = example[example.index("[[test]]") :]
    assert (K8S_FOLDER / "scrimmage.toml").read_text().endswith(tests)
