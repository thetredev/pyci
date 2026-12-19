"""Running `e2e/compose.yaml` and looking at the fleet from outside: the helpers of the E2E tests."""

import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

COMPOSE_FILE = Path(__file__).resolve().parents[2] / "e2e" / "compose.yaml"
JOBS = ("build", "test", "lint", "image_first", "image_second")  # the jobs of tests/e2e/repo/ci.py
TIMEOUT = 180.0


PODMAN_SOCKET_UNIT = "podman.socket"


def _systemctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, check=False)


def start_podman_socket() -> bool:
    """Start rootless podman's API socket unless it is already active; True if this call started it.

    Without systemd or without the `podman.socket` unit (docker hosts) nothing happens and the result is False.
    """
    if shutil.which("systemctl") is None or _systemctl("is-active", PODMAN_SOCKET_UNIT).returncode == 0:
        return False
    return _systemctl("start", PODMAN_SOCKET_UNIT).returncode == 0


def stop_podman_socket() -> None:
    _systemctl("stop", PODMAN_SOCKET_UNIT)


def engine_socket() -> Path:
    """The socket of the container engine that jobs with an image run on: docker's, else rootless podman's."""
    candidates = []
    host = os.environ.get("DOCKER_HOST", "")
    if host.startswith("unix://"):
        candidates.append(Path(host.removeprefix("unix://")))
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    candidates += [Path("/var/run/docker.sock"), Path(runtime) / "podman" / "podman.sock"]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"no container engine socket found, looked at {[str(path) for path in candidates]}")


def compose(*args: str, check: bool = True, timeout: float = 900.0) -> str:
    result = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and result.returncode != 0:
        raise AssertionError(f"docker compose {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")
    return result.stdout


def published_port(service: str, port: int) -> int:
    return int(compose("port", service, str(port)).strip().splitlines()[-1].rsplit(":", 1)[1])


def eventually[T](what: str, check: Callable[[], T | None], timeout: float = TIMEOUT) -> T:
    """Poll `check` until it returns something other than None; fail with the stack's logs if it does not."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found is not None:
            return found
        time.sleep(0.5)
    logs = compose("logs", "--no-color", "--tail", "40", check=False)
    raise AssertionError(f"timed out waiting for {what}\n--- logs ---\n{logs}")


class Stack:
    def __init__(self, coordinator: str, repo: str) -> None:
        self.coordinator = coordinator
        self.repo = repo

    def get(self, path: str) -> tuple[int, Any]:
        try:
            with urllib.request.urlopen(f"{self.coordinator}/{path}", timeout=10) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, None

    def runners(self) -> dict[str, list[str]]:
        _, body = self.get("runners")
        return {entry["runner"]: entry["tags"] for entry in body["runners"]}

    def status(self, commit: str, job: str) -> dict[str, Any]:
        return self.get(f"status/{commit}/{job}")[1]

    def has_artifact(self, runner: str, commit: str, tree: str, name: str) -> bool:
        return self.get(f"artifacts/{runner}/{commit}/files/tree-{tree}/{name}.json")[0] == 200

    def job_log(self, runner: str, commit: str) -> str:
        """The job log of a runner's run of `commit`; the runners' builds directory is shared with this host."""
        return (Path(os.environ["PYCI_E2E_BUILDS"]) / runner / commit / "job.log").read_text()

    def push_commit(self) -> str:
        """A new commit on the watched branch of the git server; returns its hash."""
        work = Path(tempfile.mkdtemp(prefix="pyci-e2e-"))
        try:
            env = {**os.environ, "GIT_AUTHOR_NAME": "e2e", "GIT_AUTHOR_EMAIL": "e2e@example.invalid"}
            env |= {"GIT_COMMITTER_NAME": "e2e", "GIT_COMMITTER_EMAIL": "e2e@example.invalid"}

            def git(*args: str) -> str:
                done = subprocess.run(["git", *args], cwd=work, env=env, capture_output=True, text=True, check=True)
                return done.stdout.strip()

            git("clone", "--quiet", self.repo, ".")
            git("commit", "--quiet", "--allow-empty", "-m", f"e2e {uuid.uuid4()}")
            git("push", "--quiet", "origin", "HEAD:main")
            return git("rev-parse", "HEAD")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def run_of(self, commit: str) -> dict[str, dict[str, Any]]:
        """The status of every job of `commit` once each one ended."""

        def ended() -> dict[str, dict[str, Any]] | None:
            statuses = {job: self.status(commit, job) for job in JOBS}
            return statuses if all(s["state"] in ("success", "failed") for s in statuses.values()) else None

        return eventually(f"the jobs of {commit} to end", ended)

    def wait_for_runners(self, names: set[str]) -> None:
        eventually(
            f"runners {sorted(names)} to announce themselves", lambda: True if names <= self.runners().keys() else None
        )
