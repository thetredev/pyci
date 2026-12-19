"""`e2e/render_config.py`: the runner image's config.toml, written from environment variables."""

import importlib.util
from pathlib import Path

import pytest

from pyci.runner.config import load_config

SCRIPT = Path(__file__).resolve().parent.parent / "e2e" / "render_config.py"
spec = importlib.util.spec_from_file_location("render_config", SCRIPT)
assert spec is not None
assert spec.loader is not None
render_config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render_config)

BASIC = {"PYCI_REPO_URL": "git://repo/pipeline.git", "RUNNER_NAME": "runner-01"}


def test_a_lone_runner_needs_only_a_repository() -> None:
    config = render_config.build_config(BASIC)
    [runner] = config.runners
    assert (runner.name, runner.url, runner.branch, runner.executor) == (
        "runner-01",
        "git://repo/pipeline.git",
        "main",
        "local",
    )
    assert (runner.tags, runner.volumes, runner.docker_host) == ((), (), None)
    assert (config.concurrent, config.check_interval) == (1, 3.0)
    assert config.builds_dir == Path("/var/lib/pyci/builds")
    assert (config.coordinator, config.listen, config.advertise) == (None, None, None)  # nothing to announce to


def test_the_repository_is_required() -> None:
    with pytest.raises(ValueError, match="PYCI_REPO_URL"):
        render_config.build_config({"RUNNER_NAME": "runner-01"})
    with pytest.raises(ValueError, match="PYCI_REPO_URL"):
        render_config.build_config({"PYCI_REPO_URL": "  "})


def test_everything_can_be_set_from_the_environment() -> None:
    config = render_config.build_config(
        {
            **BASIC,
            "PYCI_REPO_BRANCH": "release",
            "PYCI_COORDINATOR_URL": "http://pyci:8080",
            "PYCI_CHECK_INTERVAL": "0.5",
            "PYCI_CONCURRENT": "4",
            "PYCI_BUILDS_DIR": "/data/builds",
            "RUNNER_TAGS": "docker-01, gpu",
            "RUNNER_EXECUTOR": "docker",
            "RUNNER_VOLUMES": "/builds,my_nfs_volume:/shared\n/other",
            "RUNNER_DOCKER_HOST": "unix:///run/docker.sock",
        }
    )
    [runner] = config.runners
    assert (runner.branch, runner.executor) == ("release", "docker")
    assert runner.tags == ("docker-01", "gpu")
    assert runner.volumes == ("/builds", "my_nfs_volume:/shared", "/other")
    assert runner.docker_host == "unix:///run/docker.sock"
    assert (config.concurrent, config.check_interval, config.builds_dir) == (4, 0.5, Path("/data/builds"))
    assert config.coordinator == "http://pyci:8080"


def test_a_runner_with_a_coordinator_listens_and_advertises_itself_by_name() -> None:
    config = render_config.build_config({**BASIC, "PYCI_COORDINATOR_URL": "http://pyci:8080"})
    assert (config.listen, config.advertise) == ("0.0.0.0:9000", "http://runner-01:9000")
    other = render_config.build_config(
        {
            **BASIC,
            "PYCI_COORDINATOR_URL": "http://pyci:8080",
            "PYCI_LISTEN": "0.0.0.0:9100",
            "RUNNER_ADVERTISE": "http://x:1",
        }
    )
    assert (other.listen, other.advertise) == ("0.0.0.0:9100", "http://x:1")
    ported = render_config.build_config(
        {**BASIC, "PYCI_COORDINATOR_URL": "http://pyci:8080", "PYCI_LISTEN": "0.0.0.0:9100"}
    )
    assert ported.advertise == "http://runner-01:9100"  # the port follows the listener


def test_the_name_defaults_to_the_host_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(render_config.socket, "gethostname", lambda: "box")
    assert render_config.build_config({"PYCI_REPO_URL": "u"}).runners[0].name == "box"


def test_main_writes_a_config_that_loads_back(tmp_path: Path) -> None:
    path = tmp_path / "etc" / "pyci" / "config.toml"
    environ = {**BASIC, "RUNNER_TAGS": "a,b", "PYCI_COORDINATOR_URL": "http://pyci:8080"}
    assert render_config.main([str(path)], environ) == 0
    config = load_config(path)
    assert config.runners[0].tags == ("a", "b")
    assert config.advertise == "http://runner-01:9000"
    assert render_config.main([str(path)], {**environ, "RUNNER_TAGS": "c"}) == 0  # rendering again replaces it
    assert load_config(path).runners[0].tags == ("c",)
    assert len(load_config(path).runners) == 1


def test_main_reports_a_missing_repository_and_bad_usage(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert render_config.main([str(tmp_path / "c.toml")], {}) == 2
    assert "PYCI_REPO_URL" in capsys.readouterr().err
    assert not (tmp_path / "c.toml").exists()
    assert render_config.main([], BASIC) == 2
    assert "usage" in capsys.readouterr().err
