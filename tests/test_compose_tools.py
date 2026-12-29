"""The tools our Docker Compose tests rely on to check test counts, images and network use."""

import gzip
import io
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tarfile
import uuid
from pathlib import Path
from typing import Any

import pytest

from compose import check_junit, harness
from compose.harness import egress_problems
from compose.image_scan import UnreadableLayer, scan_image

ROOT = Path(__file__).parents[1]
HOOK_FOLDER = ROOT / "tests" / "compose" / "egress_hook"
CANARY = "CANARY-7f3a9c1e-token"
PRIVATE_KEY = f"-----BEGIN PRIVATE KEY-----\n{'A' * 64}\n-----END PRIVATE KEY-----\n"


# check_junit.py, which fails a CI job unless exactly N tests passed


def check_two_tests(tmp_path: Path, suite: str) -> int:
    """The exit code of the check on this suite, when two passed tests are expected."""
    path = tmp_path / "results.xml"
    path.write_text(f"<testsuites>{suite}</testsuites>")
    return check_junit.main(["check_junit.py", str(path), "2"])


@pytest.mark.parametrize(
    "suite",
    [
        '<testsuite tests="2" skipped="0"><testcase/><testcase/></testsuite>',
        '<testsuite tests="4"><testsuite tests="2"><testcase/><testcase/></testsuite></testsuite>',
    ],
    ids=["one suite", "a suite in a suite"],
)
def test_two_passed_tests_are_accepted(tmp_path: Path, suite: str) -> None:
    assert check_two_tests(tmp_path, suite) == 0


@pytest.mark.parametrize(
    "suite",
    [
        '<testsuite tests="2"><testcase/></testsuite>',
        '<testsuite tests="2"><testcase/><testcase/><testcase/></testsuite>',
        '<testsuite skipped="0"><testcase/><testcase><skipped/></testcase></testsuite>',
        '<testsuite failures="0"><testcase/><testcase><failure/></testcase></testsuite>',
        '<testsuite errors="0"><testcase/><testcase><error/></testcase></testsuite>',
        "<testsuite><testcase/><testcase><rerunFailure/></testcase></testsuite>",
        "<testsuite><testcase/><testcase><flakyFailure/></testcase></testsuite>",
        '<testsuite skipped="1"><testcase/><testcase/></testsuite>',
        '<testsuite failures="1"><testcase/><testcase/></testsuite>',
        '<testsuite errors="1"><testcase/><testcase/></testsuite>',
        '<testsuite tests="-2"><testcase/><testcase/></testsuite>',
        "",
        "not xml <",
    ],
)
def test_anything_but_two_passed_tests_is_refused(tmp_path: Path, suite: str) -> None:
    assert check_two_tests(tmp_path, suite) == 1


def test_a_missing_file_or_argument_is_refused(tmp_path: Path) -> None:
    assert check_junit.main(["check_junit.py", str(tmp_path / "none.xml"), "2"]) == 1
    assert check_junit.main(["check_junit.py"]) == 2


@pytest.mark.slow
def test_our_pytest_settings_report_an_unexpected_pass_as_a_failure(tmp_path: Path) -> None:
    """The check cannot see an unexpected pass, so pyproject.toml sets xfail_strict."""
    test_file = tmp_path / "test_x.py"
    test_file.write_text("import pytest\n\n@pytest.mark.xfail\ndef test_x():\n    pass\n")
    command = [sys.executable, "-m", "pytest", "-c", ROOT / "pyproject.toml", "-n", "0"]
    options = ["-p", "no:cacheprovider", "--junitxml=results.xml"]
    subprocess.run([*command, *options, test_file], cwd=tmp_path, capture_output=True, timeout=120)
    assert "<failure" in (tmp_path / "results.xml").read_text()


# image_scan.py, which looks for secrets in a saved image


def tar(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    return buffer.getvalue()


def save_image(tmp_path: Path, layer: bytes, other_file: bytes = b"") -> Path:
    """An image of one layer, laid out as `docker save` writes it today."""
    path = tmp_path / "image.tar"
    index = {"manifests": [{"digest": "sha256:manifest"}]}
    manifest = {"layers": [{"digest": "sha256:layer"}]}
    files = {
        "index.json": json.dumps(index).encode(),
        "blobs/sha256/manifest": json.dumps(manifest).encode(),
        "blobs/sha256/layer": layer,
        "other": other_file,
    }
    path.write_bytes(tar(files))
    return path


def save_old_image(tmp_path: Path, files: dict[str, bytes]) -> Path:
    """An image laid out as older versions of Docker write it."""
    path = tmp_path / "old-image.tar"
    manifest = [{"Layers": ["abc/layer.tar"]}]
    path.write_bytes(tar({"manifest.json": json.dumps(manifest).encode(), **files}))
    return path


def test_the_scan_finds_nothing_in_a_clean_image(tmp_path: Path) -> None:
    layer = tar({"bin/app": b"-----BEGIN PRIVATE KEY-----\n is only a marker, with no key"})
    assert scan_image(save_image(tmp_path, layer), [CANARY]) == []


def test_the_scan_finds_a_secret_in_every_kind_of_layer(tmp_path: Path) -> None:
    layer = tar({"etc/token": CANARY.encode()})
    compressed = gzip.compress(layer)
    assert CANARY.encode() not in compressed
    found = [("etc/token", f"canary {CANARY!r}")]
    for image_layer in (layer, compressed):
        hits = scan_image(save_image(tmp_path, image_layer), [CANARY])
        assert [(hit.file, hit.what) for hit in hits] == found
    hits = scan_image(save_old_image(tmp_path, {"abc/layer.tar": layer}), [CANARY])
    assert [(hit.file, hit.what) for hit in hits] == found


def test_the_scan_finds_a_secret_outside_the_layers(tmp_path: Path) -> None:
    hits = scan_image(save_image(tmp_path, tar({}), other_file=CANARY.encode()), [CANARY])
    assert [hit.file for hit in hits] == ["other"]


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_the_scan_finds_a_private_key(tmp_path: Path, line_end: str) -> None:
    layer = tar({"server.key": PRIVATE_KEY.replace("\n", line_end).encode()})
    hits = scan_image(save_image(tmp_path, layer), [])
    assert [(hit.file, hit.what) for hit in hits] == [("server.key", "pem private key")]


COMPRESSED = gzip.compress(tar({"a": random.Random(1).randbytes(50_000)}))


@pytest.mark.parametrize(
    "layer",
    [
        b"\x28\xb5\x2f\xfd" + bytes(32),
        COMPRESSED[:30_000],
        COMPRESSED[:20_000] + bytes(20_000),
        gzip.compress(b"not a tar archive " * 40),
    ],
    ids=["another format", "cut short", "damaged", "not a tar"],
)
def test_the_scan_stops_at_a_layer_it_cannot_read(tmp_path: Path, layer: bytes) -> None:
    with pytest.raises(UnreadableLayer):
        scan_image(save_image(tmp_path, layer), [CANARY])


@pytest.mark.parametrize(
    "start",
    [b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd", b"\x50\x2a\x4d\x18"],
    ids=["gzip", "bzip2", "xz", "zstd", "zstd with a skippable frame"],
)
def test_the_scan_stops_at_compressed_data_outside_the_layers(tmp_path: Path, start: bytes) -> None:
    image = save_image(tmp_path, tar({}), other_file=start + bytes(32))
    with pytest.raises(UnreadableLayer, match="outside the layer list"):
        scan_image(image, [CANARY])


def test_the_scan_stops_when_it_cannot_tell_or_find_the_layers(tmp_path: Path) -> None:
    unknown = tmp_path / "unknown.tar"
    unknown.write_bytes(tar({"config.json": b"{}"}))
    with pytest.raises(UnreadableLayer, match="cannot tell"):
        scan_image(unknown, [CANARY])
    with pytest.raises(UnreadableLayer, match="not in the archive"):
        scan_image(save_old_image(tmp_path, {}), [CANARY])


def test_the_scan_refuses_an_empty_canary(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty canary"):
        scan_image(save_image(tmp_path, tar({})), [""])


# egress_audit.py, which logs every address and child process of the agent


def run_with_hook(
    tmp_path: Path, code: str, log: str | None = "egress.log", before: str = ""
) -> subprocess.CompletedProcess[str]:
    """Run code in a new Python that loads the hook, after the code in `before`."""
    program = f"{before}\nimport site; site.addsitedir({str(HOOK_FOLDER)!r})\n{code}"
    return subprocess.run(
        [sys.executable, "-B", "-c", program],
        cwd=tmp_path,
        env={"EGRESS_AUDIT_LOG": log} if log else {},
        capture_output=True,
        text=True,
        timeout=30,
    )


def read_log(tmp_path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (tmp_path / "egress.log").read_text().splitlines()]


@pytest.mark.slow
def test_the_hook_logs_its_start_and_every_network_address(tmp_path: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        address = server.getsockname()
        code = f"""
import socket, threading
address = {address!r}
socket.create_connection(address).close()
thread = threading.Thread(target=lambda: socket.create_connection(address).close())
thread.start()
thread.join()
udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
udp.sendto(b"x", address)
udp.sendmsg([b"y"], [], 0, address)
socket.getaddrinfo("localhost", 80)
"""
        assert run_with_hook(tmp_path, code).returncode == 0

    start, *events = read_log(tmp_path)
    assert start["event"] == "start"
    assert start["ppid"] == os.getpid()
    assert start["executable"] == sys.executable
    assert start["argv"][:3] == [sys.executable, "-B", "-c"]
    assert start["scrimmage"] is False
    assert start["sitecustomize"] is False
    assert {event["pid"] for event in events} == {start["pid"]}

    sent = [(event["event"], event["address"]) for event in events if "address" in event]
    kinds = ("connect", "connect", "sendto", "sendmsg")
    assert sent == [(kind, list(address)) for kind in kinds]
    assert (events[-1]["event"], events[-1]["host"], events[-1]["port"]) == (
        "getaddrinfo",
        "localhost",
        80,
    )


@pytest.mark.slow
def test_the_hook_logs_every_child_process(tmp_path: Path) -> None:
    code = """
import os, subprocess, sys
child = [sys.executable, "-S", "-c", "pass"]
subprocess.run(child, check=True)
os.waitpid(os.posix_spawn(sys.executable, child, os.environ), 0)
os.system("true")
pid = os.fork()
if pid == 0:
    os._exit(0)
os.waitpid(pid, 0)
os.execv(sys.executable, child)
"""
    assert run_with_hook(tmp_path, code).returncode == 0
    _, *events = read_log(tmp_path)
    assert [event["event"] for event in events] == ["popen", "spawn", "system", "fork", "exec"]
    popen, spawn, system, _, exec_ = events
    child = [sys.executable, "-S", "-c", "pass"]
    assert popen["argv"] == spawn["argv"] == exec_["argv"] == child
    assert system["command"] == "true"


@pytest.mark.slow
def test_the_hook_says_when_it_came_after_scrimmage(tmp_path: Path) -> None:
    before = "import sys; sys.modules['scrimmage'] = sys.modules['sitecustomize'] = sys"
    assert run_with_hook(tmp_path, "", before=before).returncode == 0
    (start,) = read_log(tmp_path)
    assert start["scrimmage"] is True
    assert start["sitecustomize"] is True


@pytest.mark.slow
def test_the_hook_keeps_one_log_when_the_process_changes_folder(tmp_path: Path) -> None:
    code = "import os, socket; os.chdir('/'); socket.getaddrinfo('localhost', 1)"
    assert run_with_hook(tmp_path, code).returncode == 0
    assert [event["event"] for event in read_log(tmp_path)] == ["start", "getaddrinfo"]


@pytest.mark.slow
def test_the_hook_stops_a_process_it_cannot_watch(tmp_path: Path) -> None:
    result = run_with_hook(tmp_path, "print('still running')", log="no/such/folder/log")
    assert result.returncode == 70
    assert "cannot install" in result.stderr
    assert result.stdout == ""


@pytest.mark.slow
def test_the_hook_does_nothing_without_a_log_path(tmp_path: Path) -> None:
    assert run_with_hook(tmp_path, "", log=None).returncode == 0
    assert list(tmp_path.iterdir()) == []


# harness.egress_problems, which reads that log

GATEWAY = "172.17.0.1"
PYTHON = "/usr/local/bin/python"
WORKER = [PYTHON, "-c", "from multiprocessing.spawn import spawn_main; spawn_main()"]
HIDDEN = [PYTHON, "-S", "-c", "import socket"]


def start(pid: int, parent: int, argv: list[str], scrimmage: bool = False) -> dict[str, Any]:
    return {
        "event": "start",
        "pid": pid,
        "ppid": parent,
        "argv": argv,
        "scrimmage": scrimmage,
        "sitecustomize": False,
    }


def child(event: str, pid: int, argv: list[str], executable: str = "") -> dict[str, Any]:
    return {"event": event, "pid": pid, "executable": executable or argv[0], "argv": argv}


# Process 1 became uvicorn and has two multiprocessing workers, which log no popen line.
CLEAN_LOG = [
    start(1, 0, ["scrimmage-run"]),
    child("exec", 1, ["uvicorn"]),
    start(1, 0, ["uvicorn"]),
    start(8, 1, WORKER),
    start(9, 1, WORKER),
    {"pid": 8, "event": "getaddrinfo", "host": "host.docker.internal", "port": 28000},
    {"pid": 8, "event": "connect", "address": [GATEWAY, 28000]},
    {"pid": 8, "event": "sendto", "address": [f"::ffff:{GATEWAY}", 28000, 0, 0]},
    child("popen", 8, ["uname", "-p"]),
    child("popen", 8, [PYTHON, "-c", "pass"]),
    start(20, 8, [PYTHON, "-c", "pass"]),
]


def problems_in(log: list[dict[str, Any]]) -> list[str]:
    return egress_problems(
        log,
        allowed={(GATEWAY, 28000)},
        names={"host.docker.internal"},
        known_children=(("uname", ["uname", "-p"]),),
    )


def test_a_clean_egress_log_has_no_problem() -> None:
    assert problems_in(CLEAN_LOG) == []


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        (
            {"pid": 8, "event": "connect", "address": ["1.1.1.1", 28000]},
            "pid 8: connect to ['1.1.1.1', 28000]",
        ),
        (
            {"pid": 8, "event": "sendto", "address": [GATEWAY, 22]},
            f"pid 8: sendto to ['{GATEWAY}', 22]",
        ),
        (
            {"pid": 8, "event": "sendmsg", "address": ["8.8.8.8", 53]},
            "pid 8: sendmsg to ['8.8.8.8', 53]",
        ),
        (
            {"pid": 8, "event": "connect", "address": "/var/run/docker.sock"},
            "pid 8: connect to /var/run/docker.sock",
        ),
        (
            {"pid": 8, "event": "getaddrinfo", "host": "example.com", "port": 443},
            "pid 8: resolved 'example.com'",
        ),
        (child("popen", 1, HIDDEN), f"pid 1: popen {HIDDEN} wrote no start line"),
        (child("spawn", 1, HIDDEN), f"pid 1: spawn {HIDDEN} wrote no start line"),
        (
            child("popen", 8, ["uname", "-a"]),
            "pid 8: popen ['uname', '-a'] wrote no start line",
        ),
        (
            child("popen", 8, ["uname", "-p"], "/tmp/uname"),
            "pid 8: popen ['uname', '-p'] wrote no start line",
        ),
        # The one start line of this child already belongs to an earlier popen line.
        (
            child("popen", 8, [PYTHON, "-c", "pass"]),
            f"pid 8: popen {[PYTHON, '-c', 'pass']} wrote no start line",
        ),
        ({"pid": 1, "event": "system", "command": "curl x"}, "pid 1: system 'curl x'"),
        ({"pid": 1, "event": "fork"}, "pid 1: fork ''"),
        (child("exec", 1, HIDDEN), "pid 1: 2 exec lines but 2 start lines"),
    ],
)
def test_the_egress_check_names_each_kind_of_problem(line: dict[str, Any], problem: str) -> None:
    assert problems_in([*CLEAN_LOG, line]) == [problem]


def test_the_egress_check_names_a_hook_that_came_after_scrimmage() -> None:
    late = start(10, 1, WORKER, scrimmage=True)
    (problem,) = problems_in([*CLEAN_LOG, late])
    assert problem.startswith("pid 10: the hook came after Scrimmage's startup")


# harness.remove_run_images, which removes images and must touch only its own


class FakeDocker:
    """Answers `docker images` from a list, and `docker rmi` with an exit code."""

    def __init__(self, listed: list[str], rmi_exit_code: int = 0) -> None:
        self.listed = listed
        self.rmi_exit_code = rmi_exit_code
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        if command[1] == "rmi":
            return subprocess.CompletedProcess(command, self.rmi_exit_code, "", "boom")
        return subprocess.CompletedProcess(command, 0, self.listed.pop(0), "")


def test_a_run_removes_only_the_images_it_labelled(monkeypatch: pytest.MonkeyPatch) -> None:
    docker = FakeDocker(["b2\na1\nb2\n", ""])
    monkeypatch.setattr(harness.subprocess, "run", docker)
    assert harness.remove_run_images("abc") == (["a1", "b2"], [])
    listing = ["docker", "images", "-q", "--filter", "label=scrimmage.test-run=abc"]
    assert docker.commands == [listing, ["docker", "rmi", "-f", "a1", "b2"], listing]


def test_a_run_with_no_images_removes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    docker = FakeDocker([""])
    monkeypatch.setattr(harness.subprocess, "run", docker)
    assert harness.remove_run_images("abc") == ([], [])
    assert len(docker.commands) == 1


def test_a_failed_removal_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    docker = FakeDocker(["a1\n", "a1\n"], rmi_exit_code=1)
    monkeypatch.setattr(harness.subprocess, "run", docker)
    ids, problems = harness.remove_run_images("abc")
    assert ids == ["a1"]
    assert problems == ["docker rmi exited 1: boom", "still present after rmi: a1"]


def test_two_runs_tag_the_same_image_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    for run in ("one", "two"):
        monkeypatch.setenv(harness.RUN_ENV, run)
        assert harness.tag_for("scrimmage-runner", "k") == f"scrimmage-runner:k-{run}"


# These two need Docker


def _docker_usable() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True, timeout=60).returncode == 0


@pytest.mark.docker
@pytest.mark.slow
def test_scanner_finds_a_canary_in_a_real_image_and_nothing_without_it(tmp_path: Path) -> None:
    if not _docker_usable():
        pytest.fail("docker daemon is not usable, so this docker test cannot pass")
    canary = f"CANARY-{uuid.uuid4().hex}"
    tags = {name: f"scrimmage-scan-{name}-{uuid.uuid4().hex[:8]}" for name in ("with", "without")}
    try:
        for name, tag in tags.items():
            context = tmp_path / name
            context.mkdir()
            (context / "filler").write_text("filler\n")
            lines = ["FROM scratch", "COPY filler /filler"]
            if name == "with":
                (context / "token").write_text(canary)
                lines.append("COPY token /token")
            (context / "Dockerfile").write_text("\n".join(lines) + "\n")
            subprocess.run(
                ["docker", "build", "-q", "-t", tag, str(context)],
                check=True,
                capture_output=True,
                timeout=300,
            )
            subprocess.run(
                ["docker", "save", "-o", str(tmp_path / f"{name}.tar"), tag],
                check=True,
                capture_output=True,
                timeout=300,
            )
        with_hits = scan_image(tmp_path / "with.tar", [canary])
        assert [h.file for h in with_hits] == ["token"]
        assert scan_image(tmp_path / "without.tar", [canary]) == []
    finally:
        subprocess.run(["docker", "rmi", "-f", *tags.values()], capture_output=True, timeout=120)


@pytest.mark.docker
@pytest.mark.slow
def test_a_nested_pytest_leaves_the_parents_images(tmp_path: Path) -> None:
    """A pytest a test starts inherits the parent's run id; it must not remove the parent's
    images when it ends."""
    harness.require_docker()
    parent = harness.run_id()
    dummy = f"scrimmage-dummy:{uuid.uuid4().hex[:8]}"
    context = tmp_path / "context"
    context.mkdir()
    (context / "Dockerfile").write_text("FROM scratch\n")
    harness.sh(
        ["docker", "build", "-q", "-t", dummy, "--label", f"{harness.RUN_LABEL}={parent}", "."],
        timeout=120,
        cwd=context,
    )
    try:
        tests = Path(__file__).parent
        nested = tmp_path / "nested"
        nested.mkdir()
        (nested / "conftest.py").write_text((tests / "conftest.py").read_text())
        (nested / "test_x.py").write_text("def test_x():\n    pass\n")
        (nested / "pytest.ini").write_text(f"[pytest]\npythonpath = {tests}\n")
        env = {**os.environ, harness.RUN_ENV: parent}
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-n", "0", "-p", "no:cacheprovider"],
            cwd=nested,
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert harness.image_exists(dummy)
    finally:
        subprocess.run(["docker", "rmi", "-f", dummy], capture_output=True, timeout=120)
