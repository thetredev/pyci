"""The podman socket handling of the E2E harness (tests/e2e/stack.py), with a stand-in `systemctl` on PATH."""

import os
import stat
from pathlib import Path

import pytest

from tests.e2e import stack

FAKE = """#!/bin/sh
echo "$@" >> "{log}"
case "$2" in
    is-active) [ -f "{state}" ] ;;
    start) [ "$FAKE_START_FAILS" = 1 ] && exit 1; touch "{state}" ;;
    stop) rm -f "{state}" ;;
esac
"""


@pytest.fixture
def systemctl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a fake `systemctl` first on PATH; the returned file is its call log, `<tmp>/active` its socket state."""
    log = tmp_path / "calls"
    program = tmp_path / "bin" / "systemctl"
    program.parent.mkdir()
    program.write_text(FAKE.format(log=log, state=tmp_path / "active"))
    program.chmod(program.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{program.parent}:{os.environ['PATH']}")
    return log


def test_an_inactive_socket_is_started(systemctl: Path) -> None:
    assert stack.start_podman_socket()
    assert (systemctl.parent / "active").exists()
    assert systemctl.read_text().splitlines() == [
        f"--user is-active {stack.PODMAN_SOCKET_UNIT}",
        f"--user start {stack.PODMAN_SOCKET_UNIT}",
    ]


def test_an_active_socket_is_left_alone(systemctl: Path) -> None:
    (systemctl.parent / "active").touch()
    assert not stack.start_podman_socket()
    assert "start" not in systemctl.read_text()


def test_a_socket_that_cannot_be_started_is_not_ours_to_stop(systemctl: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_START_FAILS", "1")
    assert not stack.start_podman_socket()


def test_stop_stops_the_socket(systemctl: Path) -> None:
    (systemctl.parent / "active").touch()
    stack.stop_podman_socket()
    assert not (systemctl.parent / "active").exists()


def test_without_systemctl_nothing_happens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))  # an empty directory: no systemctl
    assert not stack.start_podman_socket()
