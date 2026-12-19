import fcntl
import threading
from pathlib import Path

import pytest

from pyci.constants import CONFIG_DEFAULT_BUILDS_DIR, LOCK_FILE, RUN_LOG_FILE
from pyci.runner.config import RunnerConfig
from pyci.runner.executors import LocalExecutor
from pyci.runner.lock import try_commit_lock
from pyci.runner.poller import Job


def is_locked(run_dir: Path) -> bool:
    """True if another open file description holds the lock (probed without waiting)."""
    with (run_dir / LOCK_FILE).open("a") as probe:
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(probe, fcntl.LOCK_UN)
        return False


def test_lock_is_held_inside_and_released_after(tmp_path: Path) -> None:
    run_dir = tmp_path / "runner" / "abc"  # created on demand
    with try_commit_lock(run_dir) as acquired:
        assert acquired
        assert is_locked(run_dir)
    assert not is_locked(run_dir)


def test_lock_is_released_when_the_run_raises(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError), try_commit_lock(tmp_path):
        raise RuntimeError
    assert not is_locked(tmp_path)


def test_second_holder_does_not_wait_and_does_not_release_the_first(tmp_path: Path) -> None:
    with try_commit_lock(tmp_path) as first:
        assert first
        with try_commit_lock(tmp_path) as second:
            assert not second
        assert is_locked(tmp_path)  # leaving the failed attempt must not unlock the real holder
    assert not is_locked(tmp_path)


def test_lock_can_be_taken_again_after_release(tmp_path: Path) -> None:
    for _ in range(2):
        with try_commit_lock(tmp_path) as acquired:
            assert acquired


@pytest.fixture
def executor_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def checkout(self: LocalExecutor, job: Job, repo_path: Path, log: object) -> bool:
        calls.append("checkout")
        return True

    def pipeline(self: LocalExecutor, job: Job, repo_path: Path, log: object) -> bool:
        calls.append("pipeline")
        return True

    monkeypatch.setattr(LocalExecutor, "_checkout", checkout)
    monkeypatch.setattr(LocalExecutor, "_run_pipeline", pipeline)
    return calls


def test_executor_skips_a_commit_that_is_already_running(tmp_path: Path, executor_calls: list[str]) -> None:
    executor = LocalExecutor(tmp_path / CONFIG_DEFAULT_BUILDS_DIR)
    job = Job(RunnerConfig("app", "unused"), "abc")
    run_dir = tmp_path / CONFIG_DEFAULT_BUILDS_DIR / "app" / "abc"
    run_dir.mkdir(parents=True)
    (run_dir / RUN_LOG_FILE).write_text("output of the running job")
    with try_commit_lock(run_dir):
        result = executor.run(job)
    assert result.skipped
    assert not result.success
    assert result.reason is not None
    assert "'app'" in result.reason
    assert "abc" in result.reason
    assert "already in progress" in result.reason
    assert result.log_path == run_dir / RUN_LOG_FILE
    assert result.log_path.read_text() == "output of the running job"  # not truncated
    assert executor_calls == []


def test_executor_runs_the_same_commit_again_after_the_first_run(tmp_path: Path, executor_calls: list[str]) -> None:
    executor = LocalExecutor(tmp_path / CONFIG_DEFAULT_BUILDS_DIR)
    job = Job(RunnerConfig("app", "unused"), "abc")
    first = executor.run(job)
    second = executor.run(job)
    assert (first.success, first.skipped) == (True, False)
    assert (second.success, second.skipped) == (True, False)
    assert executor_calls == ["checkout", "pipeline"] * 2


def test_concurrent_runs_of_one_commit_run_once_and_skip_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = LocalExecutor(tmp_path / CONFIG_DEFAULT_BUILDS_DIR)
    job = Job(RunnerConfig("app", "unused"), "abc")
    running = threading.Event()
    release = threading.Event()
    ran: list[str] = []

    def checkout(self: LocalExecutor, job: Job, repo_path: Path, log: object) -> bool:
        return True

    def pipeline(self: LocalExecutor, job: Job, repo_path: Path, log: object) -> bool:
        ran.append("pipeline")
        running.set()
        assert release.wait(10)
        return True

    monkeypatch.setattr(LocalExecutor, "_checkout", checkout)
    monkeypatch.setattr(LocalExecutor, "_run_pipeline", pipeline)
    results = []
    first = threading.Thread(target=lambda: results.append(executor.run(job)))
    first.start()
    assert running.wait(10)
    skipped = executor.run(job)  # while the first is in its pipeline
    release.set()
    first.join(10)
    assert skipped.skipped
    assert [result.skipped for result in results] == [False]
    assert ran == ["pipeline"]
