"""The E2E harness without an engine: podman socket handling (with a stand-in `systemctl` on PATH) and coverage."""

import os
import stat
import subprocess
from pathlib import Path

import coverage
import pytest

from tests.e2e import stack
from tests.e2e.conftest import coverage_data_file

FAKE = """#!/bin/sh
echo "$@" >> "{log}"
case "$2" in
    is-active) [ -f "{state}" ] ;;
    start) [ "$FAKE_START_FAILS" = 1 ] && exit 1; touch "{state}" ;;
    stop) rm -f "{state}" ;;
esac
"""


@pytest.fixture
def systemctl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a fake `systemctl` first on PATH; the returned file is its call log, `<tmp>/active` its socket state."""
    log = tmp_path / "calls"
    program = tmp_path / "bin" / "systemctl"
    program.parent.mkdir()
    program.write_text(FAKE.format(log=log, state=tmp_path / "active"))
    program.chmod(program.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{program.parent}:{os.environ['PATH']}")
    return log


def test_an_inactive_socket_is_started(systemctl: Path) -> None:
    assert stack.start_podman_socket()
    assert (systemctl.parent / "active").exists()
    assert systemctl.read_text().splitlines() == [
        f"--user is-active {stack.PODMAN_SOCKET_UNIT}",
        f"--user start {stack.PODMAN_SOCKET_UNIT}",
    ]


def test_an_active_socket_is_left_alone(systemctl: Path) -> None:
    (systemctl.parent / "active").touch()
    assert not stack.start_podman_socket()
    assert "start" not in systemctl.read_text()


def test_a_socket_that_cannot_be_started_is_not_ours_to_stop(systemctl: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_START_FAILS", "1")
    assert not stack.start_podman_socket()


def test_stop_stops_the_socket(systemctl: Path) -> None:
    (systemctl.parent / "active").touch()
    stack.stop_podman_socket()
    assert not (systemctl.parent / "active").exists()


def test_without_systemctl_nothing_happens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))  # an empty directory: no systemctl
    assert not stack.start_podman_socket()


def test_coverage_for_the_containers(tmp_path: Path) -> None:
    stack.prepare_coverage(tmp_path)
    assert (tmp_path / "site" / "coverage" / "__init__.py").is_file()  # a copy: the containers cannot follow links
    assert not list((tmp_path / "site" / "coverage").rglob("__pycache__"))
    assert "coverage.process_startup()" in (tmp_path / "site" / "sitecustomize.py").read_text()
    rc = (tmp_path / "coveragerc").read_text()
    assert f"data_file = {tmp_path}/data/.coverage" in rc
    assert "parallel = True" in rc
    # the containers' users are not this host's: everything is readable, only data/ is writable by all
    assert stat.S_IMODE((tmp_path / "data").stat().st_mode) == 0o777
    assert stat.S_IMODE((tmp_path / "site").stat().st_mode) == 0o755
    assert stat.S_IMODE((tmp_path / "coveragerc").stat().st_mode) == 0o644


def test_the_containers_data_goes_next_to_pytest_covs(tmp_path: Path) -> None:
    measured, target = tmp_path / "measured", tmp_path / "coverage" / ".coverage"
    (measured / "data").mkdir(parents=True)
    target.parent.mkdir()
    (measured / "data" / ".coverage.runner.12.abc").write_text("data")
    (measured / "data" / "unrelated").write_text("not coverage data")
    copies = stack.collect_coverage(measured, target)
    assert copies == [target.with_name(f"{stack.COVERAGE_DATA_PREFIX}runner.12.abc")]
    assert copies[0].read_text() == "data"


def test_the_coverage_override_is_used_only_while_measuring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(stack.COVERAGE_ENV, raising=False)
    assert stack.compose_files() == ["-f", str(stack.COMPOSE_FILE)]
    monkeypatch.setenv(stack.COVERAGE_ENV, "/somewhere")
    assert stack.compose_files() == ["-f", str(stack.COMPOSE_FILE), "-f", str(stack.COVERAGE_COMPOSE_FILE)]
    assert stack.COVERAGE_COMPOSE_FILE.is_file()


def test_the_coverage_data_file_of_the_session(pytestconfig: pytest.Config, monkeypatch: pytest.MonkeyPatch) -> None:
    class Plugin:
        cov_controller = None

    plugins = {"_cov": Plugin()}
    monkeypatch.setattr(pytestconfig.pluginmanager, "get_plugin", plugins.get)
    assert coverage_data_file(pytestconfig) is None  # --no-cov
    del plugins["_cov"]
    assert coverage_data_file(pytestconfig) is None  # no pytest-cov

    class Controller:
        cov = coverage.Coverage(data_file="somewhere/.coverage")

    plugins["_cov"] = type("Measuring", (), {"cov_controller": Controller()})()
    assert coverage_data_file(pytestconfig) == (Path.cwd() / "somewhere" / ".coverage")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def test_a_pushed_commit_holds_exactly_its_files(tmp_path: Path) -> None:
    server = tmp_path / "server.git"
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(server))
    pushed = stack.Stack("http://unused", str(server))
    first = pushed.push_commit({"ci.py": "first\n", "extra.txt": "extra\n"})
    second = pushed.push_pipeline("hooks_only")
    assert git(server, "rev-parse", "main") == second
    assert git(server, "rev-parse", f"{second}~1") == first
    assert git(server, "ls-tree", "--name-only", second).splitlines() == ["ci.py"]  # extra.txt is gone
    assert git(server, "show", f"{second}:ci.py") + "\n" == (stack.PIPELINES / "hooks_only.py").read_text()
    default = pushed.push_commit()
    assert git(server, "show", f"{default}:ci.py") + "\n" == stack.PIPELINE.read_text()


FAKE_DOCKER = """#!/bin/sh
[ "$1" = compose ] && exec echo "Job runner-x@abc failed (log: job.log)"
echo "Job runner-x@abc succeeded (log: job.log)" >&2
"""


def test_the_outcome_of_a_run_comes_from_the_runners_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program = tmp_path / "docker"
    # `docker compose logs` prints the services' logs on stdout, `docker logs` a container's stderr on stderr
    program.write_text(FAKE_DOCKER)
    program.chmod(program.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    runs = stack.Stack("http://unused", "unused")
    assert runs.outcome("runner-x", "abc") == "failed"  # `docker compose logs`
    assert runs.outcome("runner-x", "abc", container="lone") == "succeeded"  # `docker logs`


def test_a_timeout_reports_the_details_and_the_logs_without_the_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    logs = "pyci-1 | GET /status/abc/build\nrunner-01-1 | unknown flag: --security-opt label\npyci-1 | GET /runners\n"
    monkeypatch.setattr(stack, "compose", lambda *args, **kwargs: logs)
    with pytest.raises(AssertionError) as error:
        stack.eventually("the thing", lambda: None, timeout=0, details=lambda: "build: running on runner-01")
    message = str(error.value)
    assert message.startswith("timed out waiting for the thing")
    assert "build: running on runner-01" in message
    assert "unknown flag: --security-opt label" in message
    assert "GET /status/" not in message
    assert "GET /runners" not in message


def test_a_run_is_described_by_its_job_states_and_the_problems_in_its_job_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYCI_E2E_BUILDS", str(tmp_path))
    log = tmp_path / "runner-03" / "abc" / "job.log"
    log.parent.mkdir(parents=True)
    log.write_text("INFO fine\nunknown flag: --security-opt label\nINFO also fine\n")
    run = stack.Stack("http://unused", "unused")
    states = {"build": {"state": "success", "runner": "runner-03", "run_failed": False}}
    states["image_first"] = {"state": "running", "runner": "runner-03", "run_failed": True}
    monkeypatch.setattr(run, "status", lambda commit, job: states[job])
    text = run.describe_run("abc", ("build", "image_first"))
    assert "build: success on runner-03" in text
    assert "image_first: running on runner-03 (run failed)" in text
    assert "runner-03: 1 problem lines in its job log\n    unknown flag: --security-opt label" in text
    assert "INFO fine" not in text


@pytest.fixture
def sockets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Where podman's and docker's sockets would be, under tmp_path; none of them exists yet."""
    runtime = tmp_path / "run"
    (runtime / "podman").mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(stack, "DOCKER_SOCKET", tmp_path / "docker.sock")
    return {"podman": runtime / "podman" / "podman.sock", "docker": tmp_path / "docker.sock"}


def test_podman_is_preferred_over_docker(sockets: dict[str, Path]) -> None:
    sockets["podman"].touch()
    sockets["docker"].touch()
    assert stack.engine_socket() == sockets["podman"]


def test_docker_is_the_fallback(sockets: dict[str, Path]) -> None:
    sockets["docker"].touch()
    assert stack.engine_socket() == sockets["docker"]


def test_a_unix_docker_host_comes_before_the_default_docker_socket(
    sockets: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "custom.sock"
    custom.touch()
    sockets["docker"].touch()
    monkeypatch.setenv("DOCKER_HOST", f"unix://{custom}")
    assert stack.engine_socket() == custom
    monkeypatch.setenv("DOCKER_HOST", "tcp://elsewhere:2375")  # not a socket: ignored
    assert stack.engine_socket() == sockets["docker"]


def test_without_an_engine_socket_the_error_names_where_it_looked(sockets: dict[str, Path]) -> None:
    with pytest.raises(FileNotFoundError) as error:
        stack.engine_socket()
    assert str(sockets["podman"]) in str(error.value)
    assert str(sockets["docker"]) in str(error.value)


def test_a_session_without_an_engine_socket_exits_with_status_1(
    sockets: dict[str, Path], pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = pytester.path / "bin" / "docker"  # the fixture skips without a docker command
    docker.parent.mkdir()
    docker.write_text("#!/bin/sh\n")
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{docker.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    pytester.makeconftest(
        """
        import pytest
        from tests.e2e.conftest import stack  # noqa: F401

        @pytest.fixture(scope="session")
        def podman_socket():  # not the real one: it would start the user's podman.socket
            yield
        """
    )
    pytester.makepyfile("def test_it(stack):\n    raise AssertionError('not reached')\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-p", "no:cov")
    assert result.ret == 1
    result.stdout.fnmatch_lines(["*E2E tests need a container engine: no container engine socket found*"])
