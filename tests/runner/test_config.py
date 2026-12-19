from dataclasses import replace
from pathlib import Path

from pyci.constants import CONFIG_DEFAULT_PATH, EXECUTOR_DOCKER
from pyci.runner.config import Config, RunnerConfig, load_config, register_runner, save_config


def test_missing_config_gives_defaults(tmp_path: Path) -> None:
    assert load_config(tmp_path / CONFIG_DEFAULT_PATH) == Config()


def test_register_round_trips_and_replaces_by_name(tmp_path: Path) -> None:
    path = tmp_path / CONFIG_DEFAULT_PATH
    register_runner(path, RunnerConfig("app", "https://example.com/a.git"))
    config = register_runner(path, RunnerConfig("app", "https://example.com/b.git", "dev"))
    assert config.runners == [RunnerConfig("app", "https://example.com/b.git", "dev")]
    assert load_config(path) == config


def test_quotes_are_escaped(tmp_path: Path) -> None:
    path = tmp_path / CONFIG_DEFAULT_PATH
    runner = RunnerConfig('na"me', "C:\\repo")
    register_runner(path, runner)
    assert load_config(path).runners == [runner]


def test_tags_docker_host_and_coordinator_round_trip(tmp_path: Path) -> None:
    path = tmp_path / CONFIG_DEFAULT_PATH
    runner = RunnerConfig(
        "app",
        "u",
        executor=EXECUTOR_DOCKER,
        tags=("docker", "gpu"),
        volumes=("/builds", "nfs:/shared"),
        docker_host="unix:///s.sock",
    )
    register_runner(path, runner)
    config = load_config(path)
    assert config.runners == [runner]
    save_config(
        replace(config, coordinator="http://coordinator:8080", listen="0.0.0.0:9000", advertise="http://me:9000"), path
    )
    loaded = load_config(path)
    assert (loaded.coordinator, loaded.listen, loaded.advertise) == (
        "http://coordinator:8080",
        "0.0.0.0:9000",
        "http://me:9000",
    )
    assert 'tags = ["docker", "gpu"]' in path.read_text()
    assert 'volumes = ["/builds", "nfs:/shared"]' in path.read_text()


def test_optional_fields_are_not_written_when_unset(tmp_path: Path) -> None:
    path = tmp_path / CONFIG_DEFAULT_PATH
    register_runner(path, RunnerConfig("app", "u"))
    text = path.read_text()
    assert "tags" not in text
    assert "docker_host" not in text
    assert "coordinator" not in text
    assert "listen" not in text
    assert "advertise" not in text
    assert load_config(path).coordinator is None
