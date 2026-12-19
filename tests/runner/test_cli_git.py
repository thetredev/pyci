import subprocess
from pathlib import Path

import pytest

from pyci.constants import (
    CLI_COMMAND_COORDINATOR,
    CLI_COMMAND_REGISTER,
    CLI_COMMAND_RUN,
    CONFIG_DEFAULT_BRANCH,
    CONFIG_DEFAULT_PATH,
    COORDINATOR_DEFAULT_DATA_DIR,
    COORDINATOR_DEFAULT_HOST,
    COORDINATOR_DEFAULT_PORT,
    EXECUTOR_DOCKER,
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
        def __init__(self, config: object, on_job: object, availability: object = None) -> None:
            pass

        def wake(self) -> None:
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
        def __init__(self, builds_dir: Path, coordinator: str | None = None) -> None:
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
        def __init__(self, builds_dir: Path, coordinator: str | None = None) -> None:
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


def test_register_command_takes_tags_and_docker_host(tmp_path: Path) -> None:
    config_path = tmp_path / CONFIG_DEFAULT_PATH
    code = cli.main(
        [
            "--config", str(config_path), CLI_COMMAND_REGISTER, "--name", "app", "--url", "u",
            "--executor", EXECUTOR_DOCKER, "--tag", "docker", "--tag", "gpu",
            "--volume", "/builds", "--volume", "nfs:/shared",
            "--docker-host", "unix:///s.sock",
        ]
    )  # fmt: skip
    assert code == 0
    runner = load_config(config_path).runners[0]
    assert (runner.executor, runner.tags, runner.volumes, runner.docker_host) == (
        EXECUTOR_DOCKER,
        ("docker", "gpu"),
        ("/builds", "nfs:/shared"),
        "unix:///s.sock",
    )


def test_coordinator_command_serves_until_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[object] = []

    class FakeServer:
        server_address = ("127.0.0.1", 8123)

        def serve_forever(self) -> None:
            events.append("serving")

        def shutdown(self) -> None:
            events.append("shutdown")

        def server_close(self) -> None:
            events.append("closed")

    def fake_make_server(data_dir: Path, host: str, port: int) -> FakeServer:
        events.append((data_dir, host, port))
        return FakeServer()

    monkeypatch.setattr(cli, "make_server", fake_make_server)
    code = cli.main([CLI_COMMAND_COORDINATOR, "--host", "0.0.0.0", "--port", "8123", "--data-dir", str(tmp_path / "d")])
    assert code == 0
    assert events == [(tmp_path / "d", "0.0.0.0", 8123), "serving", "closed"]


def test_coordinator_command_defaults_to_a_local_address(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Path, str, int]] = []

    class FakeServer:
        server_address = ("127.0.0.1", 8080)

        def serve_forever(self) -> None: ...

        def server_close(self) -> None: ...

    monkeypatch.setattr(cli, "make_server", lambda *args: seen.append(args) or FakeServer())
    assert cli.main([CLI_COMMAND_COORDINATOR]) == 0
    assert seen == [(COORDINATOR_DEFAULT_DATA_DIR, COORDINATOR_DEFAULT_HOST, COORDINATOR_DEFAULT_PORT)]


def run_with_fakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_text: str) -> list[str]:
    events: list[str] = []

    class FakePoller:
        def __init__(self, config: object, on_job: object, availability: object = None) -> None:
            self.availability = availability

        def wake(self) -> None:
            events.append("wake")

        def run_forever(self) -> None:
            events.append("run")

        def stop(self) -> None:
            pass

    class FakePresence:
        def __init__(self, config: object, availability: object, wake: object) -> None:
            events.append("presence")

        def start(self) -> None:
            events.append("start")

        def stop(self) -> None:
            events.append("stop")

    monkeypatch.setattr(cli, "Poller", FakePoller)
    monkeypatch.setattr(cli, "Presence", FakePresence)
    path = tmp_path / "c.toml"
    path.write_text(config_text)
    assert cli.main(["--config", str(path), CLI_COMMAND_RUN]) == 0
    return events


def test_run_listens_for_the_coordinator_when_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events = run_with_fakes(tmp_path, monkeypatch, 'coordinator = "http://c:8080"\nlisten = "0.0.0.0:9000"\n')
    assert events == ["presence", "start", "run", "stop"]  # and it stops listening when the poller ends


@pytest.mark.parametrize("config_text", ["", 'coordinator = "http://c:8080"\n', 'listen = "0.0.0.0:9000"\n'])
def test_run_does_not_listen_without_a_coordinator_and_a_listen_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_text: str
) -> None:
    assert run_with_fakes(tmp_path, monkeypatch, config_text) == ["run"]
