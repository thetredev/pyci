from pathlib import Path

from pyci.constants import CONFIG_DEFAULT_PATH
from pyci.runner.config import Config, RunnerConfig, load_config, register_runner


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
