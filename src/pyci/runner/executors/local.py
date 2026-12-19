"""Local executor: clone the repo and run the user pipeline in a subprocess of this venv."""

import subprocess
import sys
from pathlib import Path

from pyci.runner.executors.base import JobResult
from pyci.runner.lock import try_commit_lock
from pyci.runner.poller import Job


class LocalExecutor:
    def __init__(self, builds_dir: Path) -> None:
        self._builds_dir = builds_dir

    def run(self, job: Job) -> JobResult:
        job_dir = self._builds_dir / job.runner.name / job.commit
        repo_path = (job_dir / "repo").resolve()
        log_path = job_dir / "job.log"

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
    def _run(args: list[str | Path], log, cwd: Path | None = None) -> bool:
        return subprocess.run(args, cwd=cwd, stdout=log, stderr=subprocess.STDOUT).returncode == 0

    def _checkout(self, job: Job, repo_path: Path, log) -> bool:
        if not repo_path.exists() and not self._run(["git", "clone", job.runner.url, repo_path], log):
            return False
        return self._run(["git", "fetch", "origin"], log, repo_path) and self._run(
            ["git", "checkout", "--force", job.commit], log, repo_path
        )

    def _run_pipeline(self, job: Job, repo_path: Path, log) -> bool:
        run_dir = (
            repo_path.parent
        )  # builds_dir/<runner>/<commit>: workspaces/ and venvs/ live here, keyed by the commit
        command = [sys.executable, "-m", "pyci.runner.worker", repo_path, job.commit, run_dir]
        return self._run(command, log, repo_path)
