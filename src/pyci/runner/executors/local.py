"""Local executor: clone the repo and run the user pipeline in a subprocess of this venv."""

import subprocess
import sys
from pathlib import Path

from pyci.constants import GIT_EXECUTABLE, GIT_REMOTE_ORIGIN, RUN_LOG_FILE, RUN_REPO_DIR, WORKER_MODULE
from pyci.runner.executors.base import JobResult
from pyci.runner.lock import try_commit_lock
from pyci.runner.poller import Job


class LocalExecutor:
    def __init__(self, builds_dir: Path) -> None:
        self._builds_dir = builds_dir

    def run(self, job: Job) -> JobResult:
        job_dir = self._builds_dir / job.runner.name / job.commit
        repo_path = (job_dir / RUN_REPO_DIR).resolve()
        log_path = job_dir / RUN_LOG_FILE

        # Same runner + same commit means the same directory, so only one run at a time. A second one
        # is skipped without touching the directory, in particular without truncating the running job's log.
        with try_commit_lock(job_dir) as acquired:
            if not acquired:
                reason = f"another run of runner {job.runner.name!r} on commit {job.commit} is already in progress"
                return JobResult(False, log_path, skipped=True, reason=reason)
            with log_path.open("w") as log:
                success = self._checkout(job, repo_path, log) and self._run_pipeline(job, repo_path, log)
        return JobResult(success, log_path)

    @staticmethod
    def _note(log, message: str) -> None:
        """Write a line in the worker's log format; flushed so it precedes the output of the next subprocess."""
        log.write(f"INFO {message}\n")
        log.flush()

    def _run(self, description: str, args: list[str | Path], log, cwd: Path | None = None) -> bool:
        """Run a command with its output in the log. Only the description is logged: URLs may carry credentials."""
        self._note(log, description)
        return subprocess.run(args, cwd=cwd, stdout=log, stderr=subprocess.STDOUT).returncode == 0

    def _checkout(self, job: Job, repo_path: Path, log) -> bool:
        if not repo_path.exists() and not self._run(
            f"Runner {job.runner.name}: cloning the repository",
            [GIT_EXECUTABLE, "clone", job.runner.url, repo_path],
            log,
        ):
            return False
        return self._run(
            "Fetching from origin", [GIT_EXECUTABLE, "fetch", GIT_REMOTE_ORIGIN], log, repo_path
        ) and self._run(
            f"Checking out commit {job.commit}", [GIT_EXECUTABLE, "checkout", "--force", job.commit], log, repo_path
        )

    def _run_pipeline(self, job: Job, repo_path: Path, log) -> bool:
        run_dir = (
            repo_path.parent
        )  # builds_dir/<runner>/<commit>: workspaces/ and venvs/ live here, keyed by the commit
        command = [sys.executable, "-m", WORKER_MODULE, repo_path, job.commit, run_dir]
        return self._run("Starting the pipeline worker", command, log, repo_path)
