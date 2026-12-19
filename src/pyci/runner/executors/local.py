"""Local executor: clone the repo and run the user pipeline in a subprocess of this venv."""

import os
import subprocess
import sys
from pathlib import Path

from pyci.constants import (
    ENV_COORDINATOR,
    ENV_DOCKER_HOST,
    ENV_EXECUTOR,
    ENV_LIST_SEPARATOR,
    ENV_REPO,
    ENV_RUNNER_NAME,
    ENV_RUNNER_TAGS,
    ENV_VOLUMES,
    ENV_VOLUMES_SEPARATOR,
    GIT_EXECUTABLE,
    GIT_REMOTE_ORIGIN,
    RUN_LOG_FILE,
    RUN_REPO_DIR,
    WORKER_MODULE,
)
from pyci.runner.executors.base import JobResult
from pyci.runner.lock import try_commit_lock
from pyci.runner.poller import Job
from pyci.runner.presence import repo_key


class LocalExecutor:
    def __init__(self, builds_dir: Path, coordinator: str | None = None) -> None:
        self._builds_dir = builds_dir
        self._coordinator = coordinator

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

    def _environment(self, job: Job) -> dict[str, str]:
        """What every process of the run learns about its runner: name, tags, executor, coordinator."""
        environment = dict(os.environ)
        environment[ENV_RUNNER_NAME] = job.runner.name
        environment[ENV_RUNNER_TAGS] = ENV_LIST_SEPARATOR.join(job.runner.tags)
        environment[ENV_EXECUTOR] = job.runner.executor
        environment[ENV_REPO] = repo_key(job.runner.url, job.runner.branch)
        for key, value in (
            (ENV_COORDINATOR, self._coordinator),
            (ENV_DOCKER_HOST, job.runner.docker_host),
            (ENV_VOLUMES, ENV_VOLUMES_SEPARATOR.join(job.runner.volumes)),
        ):
            if value:
                environment[key] = value
            elif key != ENV_DOCKER_HOST:  # a DOCKER_HOST of the runner's own environment stays
                environment.pop(key, None)
        return environment

    def _run(
        self,
        description: str,
        args: list[str | Path],
        log,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> bool:
        """Run a command with its output in the log. Only the description is logged: URLs may carry credentials."""
        self._note(log, description)
        return subprocess.run(args, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, env=env).returncode == 0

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
        return self._run("Starting the pipeline worker", command, log, repo_path, self._environment(job))
