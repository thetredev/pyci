"""Runner configuration, modeled on GitLab Runner's config.toml."""

import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from pyci.constants import (
    CONFIG_DEFAULT_BRANCH,
    CONFIG_DEFAULT_BUILDS_DIR,
    CONFIG_DEFAULT_CHECK_INTERVAL,
    CONFIG_DEFAULT_CONCURRENT,
    CONFIG_DEFAULT_EXECUTOR,
    CONFIG_KEY_BRANCH,
    CONFIG_KEY_BUILDS_DIR,
    CONFIG_KEY_CHECK_INTERVAL,
    CONFIG_KEY_CONCURRENT,
    CONFIG_KEY_EXECUTOR,
    CONFIG_KEY_NAME,
    CONFIG_KEY_RUNNERS,
    CONFIG_KEY_URL,
    CONFIG_RUNNER_TABLE,
)


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    """One `[[runners]]` entry: a repository branch to watch and how to run its jobs."""

    name: str
    url: str
    branch: str = CONFIG_DEFAULT_BRANCH
    executor: str = CONFIG_DEFAULT_EXECUTOR


@dataclass(frozen=True, slots=True)
class Config:
    concurrent: int = CONFIG_DEFAULT_CONCURRENT
    check_interval: float = CONFIG_DEFAULT_CHECK_INTERVAL
    builds_dir: Path = CONFIG_DEFAULT_BUILDS_DIR
    runners: list[RunnerConfig] = field(default_factory=list)


def load_config(path: Path) -> Config:
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text())
    return Config(
        concurrent=data.get(CONFIG_KEY_CONCURRENT, CONFIG_DEFAULT_CONCURRENT),
        check_interval=data.get(CONFIG_KEY_CHECK_INTERVAL, CONFIG_DEFAULT_CHECK_INTERVAL),
        builds_dir=Path(data.get(CONFIG_KEY_BUILDS_DIR, CONFIG_DEFAULT_BUILDS_DIR)),
        runners=[RunnerConfig(**entry) for entry in data.get(CONFIG_KEY_RUNNERS, [])],
    )


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def save_config(config: Config, path: Path) -> None:
    lines = [
        f"{CONFIG_KEY_CONCURRENT} = {config.concurrent}",
        f"{CONFIG_KEY_CHECK_INTERVAL} = {config.check_interval}",
        f"{CONFIG_KEY_BUILDS_DIR} = {_quote(str(config.builds_dir))}",
    ]
    for runner in config.runners:
        lines += [
            "",
            CONFIG_RUNNER_TABLE,
            f"{CONFIG_KEY_NAME} = {_quote(runner.name)}",
            f"{CONFIG_KEY_URL} = {_quote(runner.url)}",
            f"{CONFIG_KEY_BRANCH} = {_quote(runner.branch)}",
            f"{CONFIG_KEY_EXECUTOR} = {_quote(runner.executor)}",
        ]
    path.write_text("\n".join(lines) + "\n")


def register_runner(path: Path, runner: RunnerConfig) -> Config:
    """Add a runner to the config file, replacing any runner with the same name."""
    config = load_config(path)
    runners = [r for r in config.runners if r.name != runner.name] + [runner]
    updated = replace(config, runners=runners)
    save_config(updated, path)
    return updated
