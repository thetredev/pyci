from pathlib import Path

from pyci.runner.config import Config, RunnerConfig, load_config, register_runner


def test_missing_config_gives_defaults(tmp_path: Path) -> None:
    assert load_config(tmp_path / "config.toml") == Config()


def test_register_round_trips_and_replaces_by_name(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    register_runner(path, RunnerConfig("app", "https://example.com/a.git"))
    config = register_runner(path, RunnerConfig("app", "https://example.com/b.git", "dev"))
    assert config.runners == [RunnerConfig("app", "https://example.com/b.git", "dev")]
    assert load_config(path) == config


def test_quotes_are_escaped(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    runner = RunnerConfig('na"me', "C:\\repo")
    register_runner(path, runner)
    assert load_config(path).runners == [runner]
