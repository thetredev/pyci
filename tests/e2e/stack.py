"""Running `e2e/compose.yaml` and looking at the fleet from outside: the helpers of the E2E tests."""

import json
import os
import re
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

import coverage

COMPOSE_FILE = Path(__file__).resolve().parents[2] / "e2e" / "compose.yaml"
# Added to COMPOSE_FILE while PYCI_E2E_COVERAGE names a coverage directory (see `prepare_coverage`).
COVERAGE_COMPOSE_FILE = COMPOSE_FILE.with_name("compose.coverage.yaml")
COVERAGE_ENV = "PYCI_E2E_COVERAGE"
COVERAGE_DATA_PREFIX = ".coverage.e2e-"  # a parallel data file next to pytest-cov's, which it combines
COVERAGE_RC = """\
[run]
branch = True
parallel = True
source = pyci
data_file = {directory}/data/.coverage
# processes that never import pyci (uv's interpreter checks, git hooks) write nothing worth a warning in a job log
disable_warnings = no-data-collected, module-not-imported, module-not-measured
"""
SITECUSTOMIZE = """\
# Starts coverage in every Python process of the E2E stack that has COVERAGE_PROCESS_START (tests/e2e/stack.py).
import coverage

coverage.process_startup()
"""
JOBS = ("build", "test", "lint", "image_first", "image_second")  # the jobs of tests/e2e/repo/ci.py
PIPELINE = Path(__file__).resolve().parent / "repo" / "ci.py"  # the pipeline the git server starts with
PIPELINES = Path(__file__).resolve().parent / "pipelines"  # other pipelines, pushed as ci.py by single tests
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


DOCKER_SOCKET = Path("/var/run/docker.sock")


def engine_socket() -> Path:
    """The socket of the container engine that jobs with an image run on: rootless podman's, else docker's.

    Docker's is `$DOCKER_HOST` if that is a unix socket, else /var/run/docker.sock. Raises FileNotFoundError, naming
    everything it looked at, if neither engine has one.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    candidates = [Path(runtime) / "podman" / "podman.sock"]
    host = os.environ.get("DOCKER_HOST", "")
    if host.startswith("unix://"):
        candidates.append(Path(host.removeprefix("unix://")))
    candidates.append(DOCKER_SOCKET)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"no container engine socket found, looked at {[str(path) for path in candidates]}")


def prepare_coverage(directory: Path) -> None:
    """Fill `directory` for e2e/compose.coverage.yaml: this host's `coverage`, a sitecustomize.py, a coveragerc.

    Every container sees it at the same path; the containers' users differ from this host's, so all may read it, but
    only `data/` is writable: files they leave elsewhere (bytecode) could not be removed by this host's user.
    """
    site = directory / "site"
    shutil.copytree(Path(coverage.__file__).parent, site / "coverage", ignore=shutil.ignore_patterns("__pycache__"))
    (site / "sitecustomize.py").write_text(SITECUSTOMIZE)
    (directory / "coveragerc").write_text(COVERAGE_RC.format(directory=directory))
    (directory / "data").mkdir()
    for path in [directory, *directory.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    (directory / "data").chmod(0o777)


def collect_coverage(directory: Path, target: Path) -> list[Path]:
    """Copy the data files the stack wrote to `directory` next to `target`, pytest-cov's data file, which combines
    them with its own at the end of the session; returns the copies."""
    moved = []
    for data in sorted((directory / "data").glob(".coverage.*")):
        destination = target.with_name(COVERAGE_DATA_PREFIX + data.name.removeprefix(".coverage."))
        shutil.copyfile(data, destination)
        moved.append(destination)
    return moved


def compose_files() -> list[str]:
    files = [COMPOSE_FILE]
    if os.environ.get(COVERAGE_ENV):
        files.append(COVERAGE_COMPOSE_FILE)
    return [argument for path in files for argument in ("-f", str(path))]


def compose(*args: str, check: bool = True, timeout: float = 900.0) -> str:
    result = subprocess.run(
        ["docker", "compose", *compose_files(), *args],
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


PROBLEM = re.compile(r"ERROR|Error|error|Traceback|unknown flag|failed|denied|No such")
LOG_TAIL = 40  # lines of each log in a timeout message
NOISE = ("GET /status/", "GET /runners")  # the polling of the tests themselves: it would bury everything else


def eventually[T](
    what: str, check: Callable[[], T | None], timeout: float = TIMEOUT, details: Callable[[], str] | None = None
) -> T:
    """Poll `check` until it returns something other than None; else fail with `details()` and the stack's logs."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found is not None:
            return found
        time.sleep(0.5)
    logs = compose("logs", "--no-color", "--tail", "400", check=False)
    quiet = [line for line in logs.splitlines() if not any(noise in line for noise in NOISE)]
    message = f"timed out waiting for {what}\n"
    if details is not None:
        message += f"--- details ---\n{details()}\n"
    raise AssertionError(message + "--- logs ---\n" + "\n".join(quiet[-LOG_TAIL:]))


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

    def push_commit(self, files: dict[str, str] | None = None) -> str:
        """A new commit on the watched branch of the git server; returns its hash.

        The commit holds exactly `files` (name -> content), by default the pipeline the server starts with, so a
        test never sees what an earlier one pushed.
        """
        files = {"ci.py": PIPELINE.read_text()} if files is None else files
        work = Path(tempfile.mkdtemp(prefix="pyci-e2e-"))
        try:
            env = {**os.environ, "GIT_AUTHOR_NAME": "e2e", "GIT_AUTHOR_EMAIL": "e2e@example.invalid"}
            env |= {"GIT_COMMITTER_NAME": "e2e", "GIT_COMMITTER_EMAIL": "e2e@example.invalid"}

            def git(*args: str) -> str:
                done = subprocess.run(["git", *args], cwd=work, env=env, capture_output=True, text=True, check=True)
                return done.stdout.strip()

            git("clone", "--quiet", self.repo, ".")
            git("rm", "-r", "--quiet", "--ignore-unmatch", ".")
            for name, content in files.items():
                (work / name).write_text(content)
            git("add", "--all")
            git("commit", "--quiet", "--allow-empty", "-m", f"e2e {uuid.uuid4()}")
            git("push", "--quiet", "origin", "HEAD:main")
            return git("rev-parse", "HEAD")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def push_pipeline(self, name: str, **files: str) -> str:
        """A new commit whose ci.py is `pipelines/<name>.py`, plus `files`; returns its hash."""
        return self.push_commit({"ci.py": (PIPELINES / f"{name}.py").read_text(), **files})

    def outcome(self, runner: str, commit: str, container: str | None = None) -> str:
        """How `runner`'s run of `commit` ended, `succeeded` or `failed`, from the runner's own log.

        `container` is a container that is not a service of the stack (`docker logs` instead of `compose logs`).
        """
        pattern = re.compile(rf"Job {re.escape(runner)}@{commit} (succeeded|failed)")

        def ended() -> str | None:
            if container is None:
                logs = compose("logs", "--no-color", runner, check=False)
            else:
                done = subprocess.run(["docker", "logs", container], capture_output=True, text=True, check=False)
                logs = done.stdout + done.stderr
            found = pattern.search(logs)
            return found.group(1) if found else None

        return eventually(f"{runner} to finish its run of {commit}", ended)

    def run_of(self, commit: str, jobs: tuple[str, ...] = JOBS) -> dict[str, dict[str, Any]]:
        """The status of every one of `jobs` of `commit` once each one ended."""

        def ended() -> dict[str, dict[str, Any]] | None:
            statuses = {job: self.status(commit, job) for job in jobs}
            return statuses if all(s["state"] in ("success", "failed") for s in statuses.values()) else None

        return eventually(f"the jobs of {commit} to end", ended, details=lambda: self.describe_run(commit, jobs))

    def describe_run(self, commit: str, jobs: tuple[str, ...] = JOBS) -> str:
        """Where each job of `commit` stands and what the runners' job logs say about problems (for a failure message).

        The job logs are where a job's own error is; the coordinator only knows whether it ended.
        """
        lines = []
        for job in jobs:
            status = self.status(commit, job)
            lines.append(
                f"{job}: {status['state']} on {status['runner']}" + (" (run failed)" if status["run_failed"] else "")
            )
        builds = Path(os.environ.get("PYCI_E2E_BUILDS", ""))
        for log in sorted(builds.glob(f"*/{commit}/job.log")):
            problems = [line for line in log.read_text(errors="replace").splitlines() if PROBLEM.search(line)]
            lines.append(
                f"{log.parent.parent.name}: {len(problems)} problem lines in its job log"
                + "".join(f"\n    {line}" for line in problems[-LOG_TAIL:])
            )
        return "\n".join(lines)

    def wait_for_runners(self, names: set[str]) -> None:
        eventually(
            f"runners {sorted(names)} to announce themselves", lambda: True if names <= self.runners().keys() else None
        )
