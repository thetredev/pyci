import subprocess
from pathlib import Path

import pytest

from pyci import default_registry
from pyci.runner import worker
from pyci.runner.config import RunnerConfig
from pyci.runner.executors import LocalExecutor
from pyci.runner.poller import Job

PASSING = """
import pyci
from pyci import EventType

@pyci.job()
def test(ctx):
    (ctx.repo_path / "marker.txt").write_text(ctx.commit)

@pyci.on(EventType.JOB_FINISHED)
def done(ctx, event):
    (ctx.repo_path / "status.txt").write_text(event.payload["status"])
"""

FAILING = PASSING.replace('(ctx.repo_path / "marker.txt").write_text(ctx.commit)', "raise RuntimeError")


@pytest.fixture(autouse=True)
def clean_registry():
    default_registry._handlers.clear()
    default_registry._jobs.clear()
    yield
    default_registry._handlers.clear()
    default_registry._jobs.clear()


def make_repo(path: Path, ci_source: str | None) -> str:
    path.mkdir()

    def git(*args: str) -> str:
        env = ["-c", "user.name=t", "-c", "user.email=t@t"]
        out = subprocess.run(["git", *env, *args], cwd=path, check=True, capture_output=True)
        return out.stdout.decode().strip()

    git("init", "-b", "main")
    if ci_source is not None:
        (path / "ci.py").write_text(ci_source)
    git("add", "-A")
    git("commit", "--allow-empty", "-m", "init")
    return git("rev-parse", "HEAD")


def test_run_job_success(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, PASSING)
    assert worker.run_job(repo, "abc")
    assert (repo / "marker.txt").read_text() == "abc"
    assert (repo / "status.txt").read_text() == "success"


def test_run_job_failure_still_fires_job_finished(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, FAILING)
    assert not worker.run_job(repo, "abc")
    assert (repo / "status.txt").read_text() == "failed"


def test_missing_ci_py_fails(tmp_path: Path) -> None:
    assert not worker.run_job(tmp_path, "abc")


def test_worker_main(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, PASSING)
    assert worker.main([str(repo), "abc"]) == 0


@pytest.mark.parametrize(("source", "expected"), [(PASSING, True), (FAILING, False), (None, False)])
def test_local_executor_end_to_end(tmp_path: Path, source: str | None, expected: bool) -> None:
    origin = tmp_path / "origin"
    commit = make_repo(origin, source)
    job = Job(RunnerConfig("app", str(origin)), commit)
    result = LocalExecutor(tmp_path / "builds").run(job)
    assert result.success is expected
    assert result.log_path.exists()
    if source is PASSING:
        marker = tmp_path / "builds" / "app" / commit / "repo" / "marker.txt"
        assert marker.read_text() == commit


def test_local_executor_reports_clone_failure(tmp_path: Path) -> None:
    job = Job(RunnerConfig("app", str(tmp_path / "missing")), "abc")
    assert not LocalExecutor(tmp_path / "builds").run(job).success
