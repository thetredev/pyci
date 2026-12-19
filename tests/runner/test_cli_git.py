import subprocess
from pathlib import Path

import pytest

from pyci.constants import (
    CLI_COMMAND_REGISTER,
    CLI_COMMAND_RUN,
    CONFIG_DEFAULT_BRANCH,
    CONFIG_DEFAULT_PATH,
    GIT_EXECUTABLE,
    LOGGER_RUNNER,
    RUN_LOG_FILE,
)
from pyci.runner import cli
from pyci.runner.config import Config, RunnerConfig, load_config
from pyci.runner.executors import JobResult
from pyci.runner.git import remote_head
from pyci.runner.poller import Job


def git(cwd: Path, *args: str) -> None:
    subprocess.run([GIT_EXECUTABLE, *args], cwd=cwd, check=True, capture_output=True)


def test_remote_head_reads_local_repo(tmp_path: Path) -> None:
    git(tmp_path, "init", "-b", CONFIG_DEFAULT_BRANCH)
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", "x")
    sha = remote_head(str(tmp_path), CONFIG_DEFAULT_BRANCH)
    assert sha is not None
    assert len(sha) == 40
    assert remote_head(str(tmp_path), "nope") is None


def test_register_command_writes_config(tmp_path: Path) -> None:
    config_path = tmp_path / CONFIG_DEFAULT_PATH
    code = cli.main(["--config", str(config_path), CLI_COMMAND_REGISTER, "--name", "app", "--url", "u"])
    assert code == 0
    assert load_config(config_path).runners[0].name == "app"


def test_run_command_starts_poller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []

    class FakePoller:
        def __init__(self, config: object, on_job: object) -> None:
            pass

        def run_forever(self) -> None:
            started.append("run")

        def stop(self) -> None:
            pass

    monkeypatch.setattr(cli, "Poller", FakePoller)
    assert cli.main(["--config", str(tmp_path / "c.toml"), CLI_COMMAND_RUN]) == 0
    assert started == ["run"]


def test_job_callback_logs_result(caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    class FakeExecutor:
        def __init__(self, builds_dir: Path) -> None:
            pass

        def run(self, job: Job) -> JobResult:
            return JobResult(True, tmp_path / RUN_LOG_FILE)

    cli.EXECUTORS["fake"] = FakeExecutor
    try:
        callback = cli.make_job_callback(Config(builds_dir=tmp_path))
        with caplog.at_level("INFO", logger=LOGGER_RUNNER):
            callback(Job(RunnerConfig("app", "u", executor="fake"), "abc"))
    finally:
        del cli.EXECUTORS["fake"]
    assert "succeeded" in caplog.text


def test_job_callback_logs_why_a_job_was_skipped(caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    class SkippingExecutor:
        def __init__(self, builds_dir: Path) -> None:
            pass

        def run(self, job: Job) -> JobResult:
            return JobResult(False, tmp_path / RUN_LOG_FILE, skipped=True, reason="because of reasons")

    cli.EXECUTORS["skipping"] = SkippingExecutor
    try:
        callback = cli.make_job_callback(Config(builds_dir=tmp_path))
        with caplog.at_level("INFO", logger=LOGGER_RUNNER):
            callback(Job(RunnerConfig("app", "u", executor="skipping"), "abc"))
    finally:
        del cli.EXECUTORS["skipping"]
    assert "app@abc skipped: because of reasons" in caplog.text
    assert "succeeded" not in caplog.text
    assert "failed" not in caplog.text
