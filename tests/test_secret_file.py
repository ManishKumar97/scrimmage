"""Which files Scrimmage reads a token or a private key from, above all in a Kubernetes pod."""

import os
import secrets
from pathlib import Path
from typing import Any, NoReturn

import pytest

from scrimmage import bootstrap, config, records, service_client
from scrimmage.records import Refused, SecretFacts
from test_control_tls import pki, runner_file

TOKEN = secrets.token_hex(32)
TIMESTAMP = "..2026_11_13_09_00_00.1234567890"
USER_GROUP, EXTRA_GROUP = 10001, 20001


def pod_file(
    monkeypatch: pytest.MonkeyPatch,
    mode: int = 0o440,
    uid: int = 0,
    gid: int = EXTRA_GROUP,
    readonly: bool = True,
) -> None:
    """Make every Secret file look as Kubernetes makes it, since only root can make a real one."""
    facts = SecretFacts(mode, uid, gid, readonly)
    monkeypatch.setattr(records, "secret_facts", lambda fd: facts)
    monkeypatch.setattr(os, "getgid", lambda: USER_GROUP)
    monkeypatch.setattr(os, "getgroups", lambda: [EXTRA_GROUP])


def make_volume(folder: Path, name: str = "token", data: bytes = TOKEN.encode()) -> Path:
    """Write a Secret volume as Kubernetes does, a file in a dated folder behind two links."""
    (folder / TIMESTAMP).mkdir(parents=True)
    (folder / TIMESTAMP / name).write_bytes(data)
    (folder / "..data").symlink_to(TIMESTAMP)
    (folder / name).symlink_to(f"..data/{name}")
    return folder / name


def read_secret(path: Path) -> str:
    with os.fdopen(records.open_secret(path)) as file:
        return file.read()


@pytest.fixture
def service_stop_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real stop would end the test process."""

    def stop(message: str) -> NoReturn:
        raise RuntimeError(message)

    monkeypatch.setattr(bootstrap, "service_stop", stop)


@pytest.mark.parametrize(("mode", "gid"), [(0o440, EXTRA_GROUP), (0o400, USER_GROUP)])
def test_a_kubernetes_secret_file_is_accepted(
    mode: int, gid: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pod_file(monkeypatch, mode=mode, gid=gid)
    assert read_secret(make_volume(tmp_path)) == TOKEN


def test_a_secret_file_others_can_read_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pod_file(monkeypatch, mode=0o444)
    with pytest.raises(Refused, match="has mode 444; set the Secret volume's defaultMode to 0400"):
        read_secret(make_volume(tmp_path))


@pytest.mark.parametrize(
    ("wrong", "message"),
    [
        ({"mode": 0o460}, "has mode 460"),
        ({"mode": 0o640}, "has mode 640"),
        ({"mode": 0o550}, "has mode 550"),
        ({"uid": 4242}, "owned by uid 4242, not root"),
        (
            {"gid": 2000},
            "of group 2000, and this process runs with groups 10001, 20001; "
            "set the pod's securityContext.fsGroup to 10001",
        ),
        ({"readonly": False}, "is on a writable mount"),
    ],
    ids=["group can write", "owner can write", "can be run", "owner", "group", "writable mount"],
)
def test_a_secret_file_kubernetes_would_not_make_is_refused(
    wrong: dict[str, Any], message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pod_file(monkeypatch, **wrong)
    with pytest.raises(Refused, match=message):
        read_secret(make_volume(tmp_path))


def test_a_root_process_is_told_to_set_run_as_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pod_file(monkeypatch)
    monkeypatch.setattr(os, "getuid", lambda: 0)
    with pytest.raises(Refused, match=r"runs as root; set .*runAsUser and runAsNonRoot: true"):
        read_secret(make_volume(tmp_path))


@pytest.mark.parametrize(
    ("token_link", "data_link"),
    [
        ("../outside/token", TIMESTAMP),
        ("..data/token", "../outside"),
        ("..data/token", ".."),
        ("..data/token", "plain-folder"),
    ],
)
def test_a_link_out_of_the_folder_is_refused(
    token_link: str, data_link: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pod_file(monkeypatch)
    volume = tmp_path / "volume"
    # Each link leads to a real file, so only the shape of the links can refuse it.
    for folder in (tmp_path, tmp_path / "outside", volume / TIMESTAMP, volume / "plain-folder"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "token").write_text(TOKEN)
    (volume / "..data").symlink_to(data_link)
    (volume / "token").symlink_to(token_link)
    assert (volume / "token").read_text() == TOKEN
    with pytest.raises(Refused, match="symbolic link outside a Kubernetes Secret volume"):
        read_secret(volume / "token")


def test_a_swap_after_the_walk_cannot_change_which_file_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pod_file(monkeypatch)
    volume, attacker = tmp_path / "volume", tmp_path / "attacker"
    link = make_volume(volume)
    make_volume(attacker, data=b"x" * 64)
    real_readlink = os.readlink

    def swap_then_read(path: str, *, dir_fd: int) -> str:
        """The volume is already open at the first link, and the attacker replaces it then."""
        if attacker.exists():
            volume.rename(tmp_path / "moved")
            attacker.rename(volume)
        return real_readlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "readlink", swap_then_read)
    assert read_secret(link) == TOKEN
    assert link.read_text() == "x" * 64


def test_all_three_readers_use_the_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, service_stop_raises: None
) -> None:
    token = make_volume(tmp_path / "token-volume")
    monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", str(token))
    files = pki(tmp_path)
    key = make_volume(tmp_path / "key-volume", "tls.key", files.key.read_bytes())
    agent = config.load(runner_file(tmp_path, files.cert, key)).agent

    pod_file(monkeypatch)
    assert bootstrap.read_token_file(str(token)) == TOKEN
    assert service_client.runner_token() == TOKEN
    assert service_client.server_tls(agent, tmp_path) is not None

    pod_file(monkeypatch, readonly=False)
    with pytest.raises(RuntimeError, match="writable mount"):
        bootstrap.read_token_file(str(token))
    with pytest.raises(service_client.Setup, match="writable mount"):
        service_client.runner_token()
    with pytest.raises(service_client.Setup, match="writable mount"):
        service_client.server_tls(agent, tmp_path)


def test_a_secret_file_this_process_cannot_open_names_fsgroup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, service_stop_raises: None
) -> None:
    token = make_volume(tmp_path)
    token.chmod(0)
    monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", str(token))
    with pytest.raises(RuntimeError, match=r"securityContext\.fsGroup") as error:
        bootstrap.read_token_file(str(token))
    assert "set user:" not in str(error.value)  # that advice is for Docker
    with pytest.raises(service_client.Setup, match=r"securityContext\.fsGroup"):
        service_client.runner_token()


def test_outside_kubernetes_the_token_file_must_be_private_to_this_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, service_stop_raises: None
) -> None:
    token = tmp_path / "token"
    token.write_text(TOKEN)
    token.chmod(0o600)
    monkeypatch.setenv("SCRIMMAGE_TOKEN_FILE", str(token))
    assert bootstrap.read_token_file(str(token)) == TOKEN
    assert service_client.runner_token() == TOKEN

    token.chmod(0o640)
    message = "has mode 640; it must be 600"
    with pytest.raises(RuntimeError, match=f"{message}, readable by its owner only"):
        bootstrap.read_token_file(str(token))
    with pytest.raises(service_client.Setup, match=message):
        service_client.runner_token()

    token.chmod(0o600)
    another_user = os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: another_user)
    with pytest.raises(Refused, match="owned by another user"):
        read_secret(token)
