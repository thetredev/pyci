"""Whole runs through real executors, worker processes and venvs, against a real coordinator."""

import logging
import threading
from pathlib import Path

import pytest

from pyci.constants import (
    ENV_COORDINATOR,
    ENV_RUNNER_NAME,
    ENV_RUNNER_TAGS,
    RUN_FILES_DIR,
    RUN_REPO_DIR,
)
from pyci.runner import worker
from pyci.runner.config import Config, RunnerConfig
from pyci.runner.executors import JobResult, LocalExecutor
from pyci.runner.poller import Job
from pyci.runner.presence import Availability, Presence
from tests.runner.fleet import Coordinator
from tests.runner.test_worker_executor import clean_registry, make_repo  # noqa: F401 - the fixture and the helper

PIPELINE = """
import pyci

@pyci.job.tags("docker-01").artifacts({"abc.zip": ["abc.txt"]})
def x(ctx):
    if FAIL_X:
        raise RuntimeError("x broke")
    with ctx.files.open("abc.txt", "w") as f:
        f.write("test")

@pyci.job.needs(x).artifacts({"abc.zip": ["abc.txt"]}).tags("docker-02")
def y(ctx):
    with ctx.files.open("abc.txt") as f:
        (ctx.repo_path / "taken.txt").write_text(f.read())

FAIL_X = False
"""
WITHOUT_ARTIFACTS = PIPELINE.replace('.artifacts({"abc.zip": ["abc.txt"]})', "")


def run_fleet(tmp_path: Path, coordinator: Coordinator, source: str) -> tuple[str, JobResult, JobResult]:
    origin = tmp_path / "origin"
    commit = make_repo(origin, source)
    results: dict[str, JobResult] = {}

    def run(name: str, tag: str) -> None:
        runner = RunnerConfig(name, str(origin), tags=(tag,))
        results[name] = LocalExecutor(tmp_path / "builds", coordinator.url).run(Job(runner, commit))

    threads = [
        threading.Thread(target=run, args=args) for args in (("runner-01", "docker-01"), ("runner-02", "docker-02"))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    return commit, results["runner-01"], results["runner-02"]


def test_two_runners_run_one_pipeline_and_hand_over_an_artifact(tmp_path: Path, coordinator: Coordinator) -> None:
    commit, first, second = run_fleet(tmp_path, coordinator, PIPELINE)
    assert first.success, first.log_path.read_text()
    assert second.success, second.log_path.read_text()
    builds = tmp_path / "builds"
    assert (builds / "runner-02" / commit / RUN_REPO_DIR / "taken.txt").read_text() == "test"
    assert not (builds / "runner-01" / commit / RUN_REPO_DIR / "taken.txt").exists()  # y ran on runner-02 only
    assert "Job x runs on another runner" in second.log_path.read_text()
    assert "Job y runs on another runner" in first.log_path.read_text()
    stored = coordinator.data_dir / "runner-01" / commit / RUN_FILES_DIR / "tree-x"
    assert sorted(path.name for path in stored.iterdir()) == ["abc.zip", "abc.zip.json"]


def test_a_failure_on_one_runner_fails_the_run_on_the_other(tmp_path: Path, coordinator: Coordinator) -> None:
    commit, first, second = run_fleet(tmp_path, coordinator, PIPELINE.replace("FAIL_X = False", "FAIL_X = True"))
    assert not first.success
    assert not second.success
    assert "x broke" in first.log_path.read_text()
    assert "failed on another runner" in second.log_path.read_text()
    assert not (tmp_path / "builds" / "runner-02" / commit / RUN_REPO_DIR / "taken.txt").exists()
    assert coordinator.state.status(commit, "x")["state"] == "failed"
    assert coordinator.state.status(commit, "x")["run_failed"]


def test_a_lone_runner_refuses_jobs_whose_tags_it_lacks(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    commit = make_repo(origin, WITHOUT_ARTIFACTS)
    runner = RunnerConfig("lone", str(origin), tags=("docker-02",))  # has y's tag, not x's, and no coordinator
    result = LocalExecutor(tmp_path / "builds").run(Job(runner, commit))
    log = result.log_path.read_text()
    assert not result.success
    assert "needs the tags ['docker-01'], this runner has ['docker-02']" in log


def test_a_lone_runner_with_the_tags_runs_everything(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    commit = make_repo(origin, WITHOUT_ARTIFACTS)
    runner = RunnerConfig("lone", str(origin), tags=("docker-01", "docker-02"))
    result = LocalExecutor(tmp_path / "builds").run(Job(runner, commit))
    assert result.success, result.log_path.read_text()


def test_the_run_environment_names_the_runner(tmp_path: Path) -> None:
    runner = RunnerConfig("lone", "u", tags=("a", "b"), docker_host="unix:///s.sock")
    environment = LocalExecutor(tmp_path, "http://c:1")._environment(Job(runner, "abc"))
    assert environment[ENV_RUNNER_NAME] == "lone"
    assert environment[ENV_RUNNER_TAGS] == "a,b"
    assert environment[ENV_COORDINATOR] == "http://c:1"
    bare = LocalExecutor(tmp_path)._environment(Job(RunnerConfig("lone", "u"), "abc"))
    assert ENV_COORDINATOR not in bare
    assert bare[ENV_RUNNER_TAGS] == ""


def test_a_stale_coordinator_in_the_environment_does_not_leak(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_COORDINATOR, "http://stale:1")
    assert ENV_COORDINATOR not in LocalExecutor(tmp_path)._environment(Job(RunnerConfig("lone", "u"), "abc"))


# -- the worker's announcement of a failed run


def test_a_failed_run_is_announced_to_the_coordinator(
    tmp_path: Path, coordinator: Coordinator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_RUNNER_NAME, "runner-01")
    monkeypatch.setenv(ENV_COORDINATOR, coordinator.url)
    repo = tmp_path / "repo"
    make_repo(repo, "import pyci\n\n@pyci.job\ndef x(ctx):\n    raise RuntimeError\n")
    assert not worker.run_job(repo, "abc123", tmp_path / "run")
    assert coordinator.state.status("abc123", "x")["run_failed"]


def test_a_successful_run_is_not_announced_as_failed(
    tmp_path: Path, coordinator: Coordinator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_RUNNER_NAME, "runner-01")
    monkeypatch.setenv(ENV_COORDINATOR, coordinator.url)
    repo = tmp_path / "repo"
    make_repo(repo, "import pyci\n\n@pyci.job\ndef x(ctx): ...\n")
    assert worker.run_job(repo, "abc123", tmp_path / "run")
    assert not coordinator.state.status("abc123", "x")["run_failed"]


def test_an_unreachable_coordinator_does_not_break_the_failure_announcement(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_RUNNER_NAME, "runner-01")
    monkeypatch.setenv(ENV_COORDINATOR, "http://127.0.0.1:1")
    with caplog.at_level(logging.ERROR):
        worker._announce_failed_run("abc")
    assert "Could not tell the coordinator that the run failed" in caplog.text


def test_nothing_is_announced_without_a_coordinator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_RUNNER_NAME, raising=False)
    worker._announce_failed_run("abc")  # not a runner's process: nobody to tell, nothing raised


# -- a runner that lacks tags asks the fleet before it takes a job tree apart


def test_a_runner_that_lacks_tags_hands_the_tree_to_one_that_has_them(tmp_path: Path, coordinator: Coordinator) -> None:
    """runner-01 only has docker-01 and claims x first; runner-02 has both tags and is not running yet. The coordinator
    offers it the tree over HTTP, its listener accepts at once and wakes it, and it then runs x and y on its own."""
    origin = tmp_path / "origin"
    commit = make_repo(origin, PIPELINE)
    wake = threading.Event()
    config = Config(
        runners=[RunnerConfig("runner-02", str(origin), tags=("docker-01", "docker-02"))],
        coordinator=coordinator.url,
        listen="127.0.0.1:0",
    )
    presence = Presence(config, Availability(1), wake.set, interval=3600)
    presence.start()
    presence.announce()
    results: dict[str, JobResult] = {}

    def run(name: str, tags: tuple[str, ...], before: threading.Event | None = None) -> None:
        if before is not None:
            assert before.wait(60)  # runner-02's poller is woken by the offer, not by its check interval
        runner = RunnerConfig(name, str(origin), tags=tags)
        results[name] = LocalExecutor(tmp_path / "builds", coordinator.url).run(Job(runner, commit))

    threads = [
        threading.Thread(target=run, args=("runner-01", ("docker-01",))),
        threading.Thread(target=run, args=("runner-02", ("docker-01", "docker-02"), wake)),
    ]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
    finally:
        presence.stop()
    first, second = results["runner-01"], results["runner-02"]
    assert first.success, first.log_path.read_text()
    assert second.success, second.log_path.read_text()
    builds = tmp_path / "builds"
    assert (builds / "runner-02" / commit / RUN_REPO_DIR / "taken.txt").read_text() == "test"  # y ran there ...
    assert "Job x runs on another runner" in first.log_path.read_text()  # ... and so did x
    assert "Job y runs on another runner" in first.log_path.read_text()
    assert "runs on another runner" not in second.log_path.read_text()
    assert list(coordinator.data_dir.rglob("*.zip")) == []  # the whole tree was local to runner-02: no transfers


def test_without_a_runner_to_ask_the_tree_is_split_as_before(tmp_path: Path, coordinator: Coordinator) -> None:
    commit, first, second = run_fleet(tmp_path, coordinator, PIPELINE)
    assert first.success, first.log_path.read_text()
    assert second.success, second.log_path.read_text()
    assert sorted(path.name for path in coordinator.data_dir.rglob("*.zip")) == ["abc.zip"]
    assert commit
